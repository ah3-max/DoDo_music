"""
Gate 引擎骨架（S-007 / D-021）

三模式：off（直接放行）/ manual（暫停等人工審批）/ auto（依規則自動判定）
完整邏輯在 S-024；此處提供介面定義與 off/manual 模式的基礎實作。
"""
import logging

from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.system_kv import DEFAULT_GATES, get_json

logger = logging.getLogger(__name__)

GATE_KEYS = ("dna", "img", "music", "upload")


async def get_gate_modes(db: AsyncSession) -> dict:
    """讀取目前各關的模式（off / manual / auto）。"""
    return await get_json(db, "gates", DEFAULT_GATES)


async def check_gate(gate: str, job, db: AsyncSession) -> str:
    """
    在狀態機中呼叫，判定某關是否放行。接受 VideoJob ORM 物件（非 job_id）。

    回傳值：
      "pass"    — 直接放行（off 模式或自動通過）
      "pending" — 等待人工審批（manual 模式已設置 awaiting）
      "rejected"— 自動判定退回
    """
    modes = await get_gate_modes(db)
    mode = modes.get(gate, "off")

    if mode in ("off", "auto"):
        # auto 完整判定留 S-024，v1 放行
        return "pass"

    if mode == "manual":
        # JSONB 欄位必須重指派才被 ORM 標 dirty（in-place 修改不觸發 dirty）
        job.gate_state = {**(job.gate_state or {}), gate: "pending"}
        job.status = "awaiting"
        await db.commit()
        logger.info("Gate %s pending manual approval for job %s", gate, job.id)
        return "pending"

    return "pass"
