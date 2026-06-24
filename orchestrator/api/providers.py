"""
API-020 ~ API-022：供應商、角色、路由表管理
"""
import logging
from typing import Any, Dict, List, Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.models.db import ComfyWorkflow, ModelRole, Provider, RoutingRule
from orchestrator.models.session import get_db

router = APIRouter(tags=["providers"])
logger = logging.getLogger(__name__)


# ── Providers (API-020) ───────────────────────────────────────────────────────

class ProviderCreate(BaseModel):
    name: str
    endpoint: str
    api_key: Optional[str] = None
    models: List[str] = []


class ProviderUpdate(BaseModel):
    endpoint: Optional[str] = None
    api_key: Optional[str] = None
    models: Optional[List[str]] = None
    is_active: Optional[bool] = None


@router.get("/api/providers")
async def list_providers(db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Provider))
    rows = result.scalars().all()
    return {
        "data": [
            {
                "id": p.id, "name": p.name, "endpoint": p.endpoint,
                "has_key": bool(p.api_key), "is_active": p.is_active,
                "models": p.models,
            }
            for p in rows
        ]
    }


@router.post("/api/providers", status_code=201)
async def create_provider(body: ProviderCreate, db: AsyncSession = Depends(get_db)):
    import uuid
    row = Provider(
        id=str(uuid.uuid4()),
        name=body.name, endpoint=body.endpoint,
        api_key=body.api_key, models=body.models,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return {"data": {"id": row.id}}


@router.put("/api/providers/{provider_id}")
async def update_provider(
    provider_id: str, body: ProviderUpdate, db: AsyncSession = Depends(get_db)
):
    result = await db.execute(select(Provider).where(Provider.id == provider_id))
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail={"error": "not_found",
                                                       "message": "供應商不存在"})
    if body.endpoint is not None:
        row.endpoint = body.endpoint
    if body.api_key is not None:
        row.api_key = body.api_key
    if body.models is not None:
        row.models = body.models
    if body.is_active is not None:
        row.is_active = body.is_active
    await db.commit()
    return {"data": "ok"}


@router.delete("/api/providers/{provider_id}")
async def delete_provider(provider_id: str, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Provider).where(Provider.id == provider_id))
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail={"error": "not_found",
                                                       "message": "供應商不存在"})
    row.is_active = False  # soft disable
    await db.commit()
    return {"data": "ok"}


@router.get("/api/providers/{provider_id}/models")
async def fetch_provider_models(
    provider_id: str, db: AsyncSession = Depends(get_db)
):
    """打供應商 {endpoint}/v1/models（OpenAI 相容，如 LM Studio）列可用模型；離線回 503。

    與 ComfyUI 節點〔載入模型〕對等：填好 endpoint 即可自動列模型，免手填。
    embedding 類模型（text-embedding-*）也會回，交由前端勾選，不在後端過濾（保留彈性）。
    """
    result = await db.execute(select(Provider).where(Provider.id == provider_id))
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail={"error": "not_found",
                                                       "message": "供應商不存在"})
    url = row.endpoint.rstrip("/") + "/v1/models"
    headers = {"Authorization": f"Bearer {row.api_key}"} if row.api_key else {}
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(url, headers=headers)
            resp.raise_for_status()
            payload = resp.json()
    except Exception as e:
        raise HTTPException(status_code=503, detail={"error": "provider_unreachable",
                                                       "message": str(e)})
    ids = [m.get("id") for m in (payload.get("data") or []) if m.get("id")]
    return {"data": ids}


# ── Roles (API-021) ───────────────────────────────────────────────────────────

class RoleUpdate(BaseModel):
    provider_id: str
    model: str


@router.get("/api/roles")
async def list_roles(db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(ModelRole, Provider.name.label("provider_name"))
        .join(Provider, ModelRole.provider_id == Provider.id)
    )
    rows = result.all()
    return {
        "data": [
            {
                "id": r.ModelRole.id,
                "role": r.ModelRole.role,
                "provider_id": r.ModelRole.provider_id,
                "provider_name": r.provider_name,
                "model": r.ModelRole.model,
                "is_active": r.ModelRole.is_active,
            }
            for r in rows
        ]
    }


@router.put("/api/roles/{role_id}")
async def update_role(
    role_id: str, body: RoleUpdate, db: AsyncSession = Depends(get_db)
):
    result = await db.execute(select(ModelRole).where(ModelRole.id == role_id))
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail={"error": "not_found",
                                                       "message": "角色不存在"})
    row.provider_id = body.provider_id
    row.model = body.model
    await db.commit()
    return {"data": "ok"}


# ── Routes (API-022) ──────────────────────────────────────────────────────────

class RouteCreate(BaseModel):
    task_type: str
    genre: Optional[str] = None
    workflow_id: str
    endpoint: str
    priority: int = 0


class RouteUpdate(BaseModel):
    workflow_id: Optional[str] = None
    endpoint: Optional[str] = None
    priority: Optional[int] = None
    is_active: Optional[bool] = None


class WorkflowCreate(BaseModel):
    name: str
    task_type: str
    workflow_json: Dict[str, Any] = {}
    model_length_secs: int = 0
    description: Optional[str] = None


@router.get("/api/routes")
async def list_routes(db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(RoutingRule, ComfyWorkflow.name.label("workflow_name"))
        .join(ComfyWorkflow, RoutingRule.workflow_id == ComfyWorkflow.id)
    )
    rows = result.all()
    return {
        "data": [
            {
                "id": r.RoutingRule.id,
                "task_type": r.RoutingRule.task_type,
                "genre": r.RoutingRule.genre,
                "workflow_id": r.RoutingRule.workflow_id,
                "workflow_name": r.workflow_name,
                "endpoint": r.RoutingRule.endpoint,
                "priority": r.RoutingRule.priority,
                "is_active": r.RoutingRule.is_active,
            }
            for r in rows
        ]
    }


@router.post("/api/routes", status_code=201)
async def create_route(body: RouteCreate, db: AsyncSession = Depends(get_db)):
    import uuid
    row = RoutingRule(
        id=str(uuid.uuid4()),
        task_type=body.task_type, genre=body.genre,
        workflow_id=body.workflow_id, endpoint=body.endpoint,
        priority=body.priority,
    )
    db.add(row)
    await db.commit()
    return {"data": {"id": row.id}}


@router.put("/api/routes/{route_id}")
async def update_route(
    route_id: str, body: RouteUpdate, db: AsyncSession = Depends(get_db)
):
    result = await db.execute(select(RoutingRule).where(RoutingRule.id == route_id))
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail={"error": "not_found",
                                                       "message": "路由規則不存在"})
    if body.workflow_id is not None:
        row.workflow_id = body.workflow_id
    if body.endpoint is not None:
        row.endpoint = body.endpoint
    if body.priority is not None:
        row.priority = body.priority
    if body.is_active is not None:
        row.is_active = body.is_active
    await db.commit()
    return {"data": "ok"}


@router.delete("/api/routes/{route_id}")
async def delete_route(route_id: str, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(RoutingRule).where(RoutingRule.id == route_id))
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail={"error": "not_found",
                                                       "message": "路由規則不存在"})
    row.is_active = False
    await db.commit()
    return {"data": "ok"}


# ── Workflows ─────────────────────────────────────────────────────────────────

@router.get("/api/workflows")
async def list_workflows(db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(ComfyWorkflow))
    rows = result.scalars().all()
    return {
        "data": [
            {
                "id": r.id, "name": r.name, "task_type": r.task_type,
                "model_length_secs": r.model_length_secs,
                "description": r.description,
            }
            for r in rows
        ]
    }


@router.post("/api/workflows", status_code=201)
async def create_workflow(body: WorkflowCreate, db: AsyncSession = Depends(get_db)):
    import uuid
    row = ComfyWorkflow(
        id=str(uuid.uuid4()),
        name=body.name, task_type=body.task_type,
        workflow_json=body.workflow_json,
        model_length_secs=body.model_length_secs,
        description=body.description,
    )
    db.add(row)
    await db.commit()
    return {"data": {"id": row.id}}
