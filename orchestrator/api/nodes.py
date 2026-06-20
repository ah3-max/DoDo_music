"""
API：生成節點（工作站）管理 — Part 2 節點與模型管理（D-A）

節點 = ComfyUI / studio 等生成工作站，是一等公民：CRUD + 讀該節點模型清單（下拉）
+ 測試反應秒數（並寫回 last_latency_ms 供 Part 3 硬體監控節點延遲區）。

GET    /api/comfy-nodes              列所有節點（含 last_latency_ms）
POST   /api/comfy-nodes              新增節點（name/endpoint/kind）
PUT    /api/comfy-nodes/{id}         編輯
DELETE /api/comfy-nodes/{id}         soft 停用（is_active=False，NG-008）
GET    /api/comfy-nodes/{id}/models  即時拉該節點 /object_info → {loader:[模型...]}
POST   /api/comfy-nodes/{id}/test    ping 該節點 → {ok, latency_ms}，寫回 last_*
"""
import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.clients.comfy import ComfyError, get_comfy_client
from orchestrator.models.db import ComfyNode
from orchestrator.models.session import get_db

router = APIRouter(tags=["nodes"])
logger = logging.getLogger(__name__)


# ── Pydantic schemas ───────────────────────────────────────────────────────────

class NodeCreate(BaseModel):
    name: str
    endpoint: str
    kind: str = "comfyui"
    note: Optional[str] = None


class NodeUpdate(BaseModel):
    name: Optional[str] = None
    endpoint: Optional[str] = None
    kind: Optional[str] = None
    is_active: Optional[bool] = None
    note: Optional[str] = None


# ── Helpers ─────────────────────────────────────────────────────────────────────

def _node_row(n: ComfyNode) -> dict:
    return {
        "id": n.id,
        "name": n.name,
        "endpoint": n.endpoint,
        "kind": n.kind,
        "is_active": n.is_active,
        "last_tested_at": n.last_tested_at.isoformat() if n.last_tested_at else None,
        "last_latency_ms": n.last_latency_ms,
        "note": n.note,
    }


async def _get_node_or_404(node_id: str, db: AsyncSession) -> ComfyNode:
    row = (await db.execute(
        select(ComfyNode).where(ComfyNode.id == node_id)
    )).scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail={"error": "not_found",
                                                     "message": "節點不存在"})
    return row


# ── Routes ────────────────────────────────────────────────────────────────────

@router.get("/api/comfy-nodes")
async def list_nodes(db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(
        select(ComfyNode).order_by(ComfyNode.created_at.asc())
    )).scalars().all()
    return {"data": [_node_row(n) for n in rows]}


@router.post("/api/comfy-nodes", status_code=201)
async def create_node(body: NodeCreate, db: AsyncSession = Depends(get_db)):
    row = ComfyNode(
        id=str(uuid.uuid4()),
        name=body.name, endpoint=body.endpoint.rstrip("/"),
        kind=body.kind, note=body.note,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return {"data": {"id": row.id}}


@router.put("/api/comfy-nodes/{node_id}")
async def update_node(
    node_id: str, body: NodeUpdate, db: AsyncSession = Depends(get_db)
):
    row = await _get_node_or_404(node_id, db)
    if body.name is not None:
        row.name = body.name
    if body.endpoint is not None:
        row.endpoint = body.endpoint.rstrip("/")
    if body.kind is not None:
        row.kind = body.kind
    if body.is_active is not None:
        row.is_active = body.is_active
    if body.note is not None:
        row.note = body.note
    await db.commit()
    return {"data": "ok"}


@router.delete("/api/comfy-nodes/{node_id}")
async def delete_node(node_id: str, db: AsyncSession = Depends(get_db)):
    row = await _get_node_or_404(node_id, db)
    row.is_active = False   # soft 停用（NG-008，不硬刪）
    await db.commit()
    return {"data": "ok"}


@router.get("/api/comfy-nodes/{node_id}/models")
async def node_models(node_id: str, db: AsyncSession = Depends(get_db)):
    """即時拉該節點 /object_info → 依 loader 分組的可用模型清單（供前端下拉）。"""
    node = await _get_node_or_404(node_id, db)
    try:
        models = await get_comfy_client().list_models(node.endpoint)
    except (ComfyError, Exception) as e:
        # 節點離線/逾時：不 500，回 503 讓前端誠實顯示「拉不到」
        raise HTTPException(status_code=503, detail={
            "error": "node_unreachable",
            "message": f"無法讀取節點模型：{e}",
        })
    return {"data": models}


@router.post("/api/comfy-nodes/{node_id}/test")
async def test_node(node_id: str, db: AsyncSession = Depends(get_db)):
    """ping 節點測往返秒數；成功/失敗都寫回 last_tested_at，失敗清空 last_latency_ms。"""
    node = await _get_node_or_404(node_id, db)
    now = datetime.now(timezone.utc)
    try:
        latency = await get_comfy_client().ping(node.endpoint)
        node.last_latency_ms = round(latency * 1000, 1)
        node.last_tested_at = now
        await db.commit()
        return {"data": {"ok": True, "latency_ms": node.last_latency_ms}}
    except Exception as e:
        node.last_latency_ms = None
        node.last_tested_at = now
        await db.commit()
        logger.info("node test failed node=%s endpoint=%s err=%s",
                    node_id, node.endpoint, e)
        return {"data": {"ok": False, "error": str(e)}}
