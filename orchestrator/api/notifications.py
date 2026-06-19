"""
API：通知中心（S-028 / FR-014）

通知**衍生自任務狀態**，不另建資料表（D-040：避免為單一視圖加表）。映射規則：
  - awaiting              → 待審批
  - ready                → 待上傳
  - error（stoploss: …）  → 停損（error_reason 以 'stoploss:' 開頭，
                             由 statemachine._handle_auto_reject 達上限時寫入）
  - error（其他/空）      → 錯誤

GET /api/notifications — 四類彙整 + 計數，供 Dashboard 通知中心與外部消費者使用。
（即時推播 n8n/Telegram 走 orchestrator.notify；此端點是「目前待辦」的快照查詢。）
"""
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.models.db import VideoJob
from orchestrator.models.session import get_db

router = APIRouter(prefix="/api/notifications", tags=["notifications"])
logger = logging.getLogger(__name__)

STAGE_NAMES = ["選材", "DNA腳本", "生圖選圖", "圖生影片", "音樂製作", "文案", "待上傳"]

# 停損型 error 的判別前綴（與 statemachine._handle_auto_reject 寫入的 error_reason 對齊）
STOPLOSS_PREFIX = "stoploss:"

# 通知狀態（撈取與分類用）；非這些狀態的任務不進通知中心。
# `ready` 自 D-041 起為單一語意（待上傳）；操作者按「上傳完成」後任務轉終態 `uploaded`
# （見 api/jobs.mark_uploaded），刻意不列入此集合 → 已上傳任務自動離開通知中心。
# 切勿為「過濾已上傳」在查詢層補 uploaded_at IS NULL：狀態轉移已根治，補過濾＝第二份漂移源。
NOTIFY_STATUSES = ("awaiting", "ready", "error")


def categorize(job: VideoJob) -> Optional[str]:
    """把單一任務映射到通知類別；非通知狀態回 None。純函式，便於測試。"""
    if job.status == "awaiting":
        return "awaiting"
    if job.status == "ready":
        return "ready"
    if job.status == "error":
        reason = (job.error_reason or "").lstrip()
        return "stoploss" if reason.startswith(STOPLOSS_PREFIX) else "error"
    return None


def _notif_item(job: VideoJob) -> Dict[str, Any]:
    return {
        "id": job.id,
        "title": job.title,
        "stage": job.stage,
        "stage_name": STAGE_NAMES[job.stage] if 0 <= job.stage < len(STAGE_NAMES) else "?",
        "status": job.status,
        "error_reason": job.error_reason,
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
    }


@router.get("")
async def list_notifications(db: AsyncSession = Depends(get_db)):
    """四類通知彙整（衍生自任務狀態，不另建表）。"""
    stmt = (
        select(VideoJob)
        .where(VideoJob.status.in_(NOTIFY_STATUSES))
        .order_by(VideoJob.updated_at.desc())
    )
    rows = (await db.execute(stmt)).scalars().all()

    items: Dict[str, List[Dict[str, Any]]] = {
        "awaiting": [], "ready": [], "stoploss": [], "error": [],
    }
    for job in rows:
        cat = categorize(job)
        if cat:
            items[cat].append(_notif_item(job))

    summary = {k: len(v) for k, v in items.items()}
    summary["total"] = sum(summary.values())
    return {"data": {"summary": summary, "items": items}}
