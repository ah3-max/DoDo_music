"""
通知事件（可重用）。

S-024 G4：抽出原本綁在 packaging._notify 的通知邏輯為可重用函式，讓 gate hold
等事件也能發通知。
S-028：補 stoploss_hit / error 事件與模板；Dashboard 通知中心改由任務狀態衍生
（awaiting/ready/error，見 api/notifications.py），不另建資料表。

設計：n8n webhook + Telegram，任一失敗一律 swallow，**絕不阻斷主流程**。
"""
import logging
import os

import httpx

from orchestrator.config import settings

logger = logging.getLogger(__name__)

# 事件 → Telegram 文案模板（format 可用 job_id/title/gate/loop/stage/reason/event）
_EVENT_TEXT = {
    "ready_for_upload": "✅ BGM Factory\n任務 {job_id} 完成待上傳\n{title}",
    "gate_pending": "🚧 BGM Factory\n任務 {job_id} 關卡「{gate}」等待人工審批\n{title}",
    "stoploss_hit": "⛔ BGM Factory\n任務 {job_id} 觸發停損上限（迴圈 {loop}），已停下需人工介入\n{title}",
    "error": "❌ BGM Factory\n任務 {job_id} 階段 {stage} 發生錯誤\n{reason}",
}


async def notify_event(event: str, job, **extra) -> None:
    """發出一則通知事件（n8n + Telegram）。失敗不拋例外。"""
    payload = {
        "event": event,
        "job_id": getattr(job, "id", None),
        "title": getattr(job, "title", None),
        "project_dir": getattr(job, "project_dir", None),
        **extra,
    }
    await _send_n8n(payload)
    await _send_telegram(event, payload)


async def _send_n8n(payload: dict) -> None:
    if not settings.n8n_webhook_url:
        return
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            await client.post(settings.n8n_webhook_url, json=payload)
        logger.info("notify: n8n webhook sent (event=%s job=%s)",
                    payload.get("event"), payload.get("job_id"))
    except Exception as e:
        logger.warning("notify: n8n webhook failed: %s", e)


async def _send_telegram(event: str, payload: dict) -> None:
    if not settings.telegram_bot_token:
        return
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not chat_id:
        return
    template = _EVENT_TEXT.get(event, "BGM Factory: {event} job {job_id}")
    try:
        msg = template.format(
            event=event,
            job_id=payload.get("job_id"),
            title=payload.get("title") or "",
            gate=payload.get("gate") or "",
            loop=payload.get("loop") or "",
            stage="" if payload.get("stage") is None else payload.get("stage"),
            reason=payload.get("reason") or "",
        )
    except Exception:
        msg = f"BGM Factory: {event} job {payload.get('job_id')}"
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            await client.post(
                f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage",
                json={"chat_id": chat_id, "text": msg},
            )
        logger.info("notify: Telegram sent (event=%s job=%s)", event, payload.get("job_id"))
    except Exception as e:
        logger.warning("notify: Telegram failed: %s", e)
