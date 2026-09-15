"""
三層登錄/路由表查詢函式（S-005 / D-005）。

resolve_role(role, db)       → { endpoint, api_key, model }
resolve_route(task_type, db, genre=None) → { workflow_json, endpoint, model_length_secs }

換模型 = 改 comfy_workflow.workflow_json
換機器 = 改 routing_rule.endpoint
換角色對應 = 改 model_role
以上皆不動主流程程式。
"""
import logging
from typing import Any, Dict, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.models.db import ComfyWorkflow, ModelRole, Provider, RoutingRule

logger = logging.getLogger(__name__)


class RoutingError(Exception):
    pass


async def resolve_role(role: str, db: AsyncSession) -> Dict[str, Any]:
    """
    查角色登錄表，回傳 { endpoint, api_key, model, name }。
    找不到時拋 RoutingError。

    name 為供應商名稱（H-3：llm client 用來判斷是否為 LM Studio→純文字關思考）。
    """
    stmt = (
        select(Provider.endpoint, Provider.api_key, Provider.name, ModelRole.model)
        .join(Provider, ModelRole.provider_id == Provider.id)
        .where(ModelRole.role == role, ModelRole.is_active.is_(True),
               Provider.is_active.is_(True))
        .limit(1)
    )
    result = await db.execute(stmt)
    row = result.fetchone()
    if not row:
        raise RoutingError(f"No active provider found for role: {role!r}")
    return {"endpoint": row.endpoint, "api_key": row.api_key,
            "model": row.model, "name": row.name}


async def resolve_local_provider(db: AsyncSession) -> Optional[Dict[str, Any]]:
    """找第一個無金鑰（本地）且 active 的供應商，供線上失敗時退回（D-006）；找不到回 None。"""
    stmt = (
        select(Provider.endpoint, Provider.models, Provider.name)
        .where(Provider.api_key.is_(None), Provider.is_active.is_(True))
        .limit(1)
    )
    result = await db.execute(stmt)
    row = result.fetchone()
    if not row:
        return None
    model = row.models[0] if row.models else "default"
    return {"endpoint": row.endpoint, "api_key": None, "model": model, "name": row.name}


async def resolve_route(
    task_type: str,
    db: AsyncSession,
    genre: Optional[str] = None,
) -> Dict[str, Any]:
    """
    查生成路由表，回傳 { workflow_id, workflow_json, endpoint, model_length_secs }。

    優先順序：
    1. task_type + genre 精確匹配（priority 最小）
    2. task_type + genre=NULL 通配（priority 最小）
    找不到任何匹配時拋 RoutingError。
    """
    # 先試精確匹配
    if genre:
        row = await _query_route(db, task_type, genre)
        if row:
            return row

    # 通配匹配
    row = await _query_route(db, task_type, None)
    if row:
        return row

    raise RoutingError(
        f"No active routing rule for task_type={task_type!r}, genre={genre!r}"
    )


async def _query_route(
    db: AsyncSession, task_type: str, genre: Optional[str]
) -> Optional[Dict[str, Any]]:
    stmt = (
        select(
            RoutingRule.id,
            RoutingRule.endpoint,
            ComfyWorkflow.id.label("workflow_id"),
            ComfyWorkflow.workflow_json,
            ComfyWorkflow.model_length_secs,
        )
        .join(ComfyWorkflow, RoutingRule.workflow_id == ComfyWorkflow.id)
        .where(
            RoutingRule.task_type == task_type,
            RoutingRule.is_active.is_(True),
        )
        .order_by(RoutingRule.priority.asc())
        .limit(1)
    )
    if genre is not None:
        stmt = stmt.where(RoutingRule.genre == genre)
    else:
        stmt = stmt.where(RoutingRule.genre.is_(None))

    result = await db.execute(stmt)
    row = result.fetchone()
    if not row:
        return None

    return {
        "route_id": row.id,
        "workflow_id": row.workflow_id,
        "workflow_json": row.workflow_json,
        "endpoint": row.endpoint,
        "model_length_secs": row.model_length_secs,
    }
