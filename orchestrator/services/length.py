"""
FR-009 / D-023：片長依模型能力自動初值（純函式 + 路由查詢）。

suggest_length_min：由音樂/影片模型單次可生成秒數推建議片長（夾在 [MIN,MAX] 分鐘）。
規則：音樂模型秒數 × 6 段家族（intro/main/variation/extension/contrast/outro）÷ 60。
路由查無 → fallback 預設 60。
"""
import logging
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

MIN_MIN = 10
MAX_MIN = 180
DEFAULT_MIN = 60
_FAMILY_SEGMENTS = 6   # intro/main/variation/extension/contrast/outro


def suggest_length_min(music_secs: float, video_secs: float) -> int:
    """回建議片長（分鐘），夾在 [MIN_MIN, MAX_MIN]。

    music_secs 無效（≤0）→ 回 DEFAULT_MIN。video_secs 目前僅供 basis 顯示，不入公式
    （影片以循環補長，長度由音樂主導）。
    """
    if not music_secs or music_secs <= 0:
        return DEFAULT_MIN
    raw = music_secs * _FAMILY_SEGMENTS / 60.0
    return int(max(MIN_MIN, min(MAX_MIN, round(raw))))


async def length_suggestion(db: AsyncSession) -> dict:
    """讀 video/music 路由的 model_length_secs → 建議片長 + 依據。"""
    from orchestrator.routing import RoutingError, resolve_route

    music_secs = 0
    video_secs = 0
    fallback = False
    for task, setter in (("music", "music"), ("video", "video")):
        try:
            route = await resolve_route(task, db)
            secs = int(route.get("model_length_secs") or 0)
        except RoutingError:
            secs = 0
            fallback = True
        if task == "music":
            music_secs = secs
        else:
            video_secs = secs

    suggested = suggest_length_min(music_secs, video_secs)
    rule = "music_secs × 6 段家族 ÷ 60，夾 [10,180]"
    if fallback or music_secs <= 0:
        rule += "（fallback：路由查無模型秒數，用預設 60）"
    return {
        "suggested_min": suggested,
        "min_min": MIN_MIN,
        "max_min": MAX_MIN,
        "basis": {
            "music_model_secs": music_secs,
            "video_model_secs": video_secs,
            "rule": rule,
        },
    }
