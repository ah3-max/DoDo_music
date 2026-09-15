"""
API-010 ~ API-014：系統設定端點

GET/PUT /api/config/windows     — 時段窗
GET/PUT /api/config/gates       — Gate 開關（三模式）
GET/PUT /api/config/stoploss    — 停損上限
GET/PUT /api/config/schedule    — 排程
GET/PUT /api/config/retention   — 保留與清理策略（API-014）
"""
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.models.db import (
    RetentionConfig, ScheduleConfig, StoplossConfig, TimeWindow,
)
from orchestrator.models.session import get_db

router = APIRouter(prefix="/api/config", tags=["config"])
logger = logging.getLogger(__name__)


# ── /windows ──────────────────────────────────────────────────────────────────

class WindowUpdate(BaseModel):
    name: str
    start_time: str   # "HH:MM"
    end_time: str
    allowed_levels: List[str]


@router.get("/windows")
async def get_windows(db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(TimeWindow))
    windows = result.scalars().all()
    return {
        "data": [
            {
                "id": w.id, "name": w.name,
                "start_time": str(w.start_time)[:5],
                "end_time": str(w.end_time)[:5],
                "allowed_levels": w.allowed_levels,
            }
            for w in windows
        ]
    }


@router.put("/windows")
async def update_windows(body: List[WindowUpdate], db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(TimeWindow))
    existing = {w.name: w for w in result.scalars().all()}

    from datetime import time as dtime
    for item in body:
        w = existing.get(item.name)
        if w is None:
            raise HTTPException(status_code=404, detail={
                "error": "not_found", "message": f"時段 {item.name!r} 不存在"
            })
        start_parts = [int(x) for x in item.start_time.split(":")]
        end_parts = [int(x) for x in item.end_time.split(":")]
        w.start_time = dtime(*start_parts)
        w.end_time = dtime(*end_parts)
        w.allowed_levels = item.allowed_levels

    await db.commit()
    return {"data": "ok"}


# ── /gates ────────────────────────────────────────────────────────────────────
# Gate 三模式（off/manual/auto）存於 system_kv 表（key='gates'，value 為 JSON）。

class GatesUpdate(BaseModel):
    dna: str = "off"      # off / manual / auto
    img: str = "off"
    music: str = "off"
    upload: str = "manual"   # 上傳前固定手動，不可關閉

VALID_MODES = ("off", "manual", "auto")
GATE_KEYS = ("dna", "img", "music", "upload")


@router.get("/gates")
async def get_gates(db: AsyncSession = Depends(get_db)):
    return {"data": await _load_gates(db)}


@router.put("/gates")
async def update_gates(body: GatesUpdate, db: AsyncSession = Depends(get_db)):
    for key in GATE_KEYS[:-1]:  # upload 不可改
        mode = getattr(body, key)
        if mode not in VALID_MODES:
            raise HTTPException(status_code=422, detail={
                "error": "invalid_mode",
                "message": f"gate {key} mode 必須為 {VALID_MODES}"
            })
    if body.upload != "manual":
        raise HTTPException(status_code=422, detail={
            "error": "locked", "message": "上傳前 Gate 固定手動，不可更改"
        })
    await _save_gates(db, body.dict())
    return {"data": body.dict()}


async def _load_gates(db: AsyncSession) -> dict:
    from orchestrator.system_kv import DEFAULT_GATES, get_json
    return await get_json(db, "gates", DEFAULT_GATES)


async def _save_gates(db: AsyncSession, gates: dict):
    from orchestrator.system_kv import set_json
    await set_json(db, "gates", gates)


# ── /stoploss ─────────────────────────────────────────────────────────────────

class StoplossUpdate(BaseModel):
    loop_type: str
    max_iterations: int
    max_minutes: int


@router.get("/stoploss")
async def get_stoploss(db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(StoplossConfig))
    rows = result.scalars().all()
    return {
        "data": [
            {
                "loop_type": r.loop_type, "max_iterations": r.max_iterations,
                "max_minutes": r.max_minutes,
            }
            for r in rows
        ]
    }


@router.put("/stoploss")
async def update_stoploss(body: List[StoplossUpdate], db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(StoplossConfig))
    existing = {r.loop_type: r for r in result.scalars().all()}
    for item in body:
        row = existing.get(item.loop_type)
        if row is None:
            raise HTTPException(status_code=404, detail={
                "error": "not_found", "message": f"loop_type {item.loop_type!r} 不存在"
            })
        if item.max_iterations < 1 or item.max_iterations > 20:
            raise HTTPException(status_code=422, detail={
                "error": "out_of_range", "message": "max_iterations 需 1–20"
            })
        if item.max_minutes < 1 or item.max_minutes > 90:
            raise HTTPException(status_code=422, detail={
                "error": "out_of_range", "message": "max_minutes 需 1–90"
            })
        row.max_iterations = item.max_iterations
        row.max_minutes = item.max_minutes
    await db.commit()
    return {"data": "ok"}


# ── /schedule ─────────────────────────────────────────────────────────────────

class ScheduleUpdate(BaseModel):
    enabled: bool
    daily_time: str   # "HH:MM"
    max_queue_depth: int = 5


@router.get("/schedule")
async def get_schedule(db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(ScheduleConfig).where(ScheduleConfig.id == "default")
    )
    row = result.scalar_one_or_none()
    if not row:
        return {"data": {"enabled": True, "daily_time": "02:00", "max_queue_depth": 5}}
    return {
        "data": {
            "enabled": row.enabled,
            "daily_time": str(row.daily_time)[:5],
            "max_queue_depth": row.max_queue_depth,
        }
    }


@router.put("/schedule")
async def update_schedule(body: ScheduleUpdate, db: AsyncSession = Depends(get_db)):
    from datetime import time as dtime
    result = await db.execute(
        select(ScheduleConfig).where(ScheduleConfig.id == "default")
    )
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail={"error": "not_found",
                                                       "message": "排程設定不存在"})
    parts = [int(x) for x in body.daily_time.split(":")]
    row.enabled = body.enabled
    row.daily_time = dtime(*parts)
    row.max_queue_depth = body.max_queue_depth
    await db.commit()
    # 設定變更即時生效（APScheduler trigger 在記憶體，改了要 reload）
    from orchestrator.scheduler import get_scheduler_service
    await get_scheduler_service().reload()
    return {"data": "ok"}


# ── /retention  (API-014) ─────────────────────────────────────────────────────

class RetentionUpdate(BaseModel):
    tier: str
    days: int
    trigger: str
    enabled: bool


@router.get("/retention")
async def get_retention(db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(RetentionConfig))
    rows = result.scalars().all()
    return {
        "data": [
            {
                "tier": r.tier, "days": r.days,
                "trigger": r.trigger, "enabled": r.enabled,
            }
            for r in rows
        ]
    }


@router.put("/retention")
async def update_retention(body: List[RetentionUpdate], db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(RetentionConfig))
    existing = {r.tier: r for r in result.scalars().all()}
    for item in body:
        row = existing.get(item.tier)
        if row is None:
            raise HTTPException(status_code=404, detail={
                "error": "not_found", "message": f"tier {item.tier!r} 不存在"
            })
        if item.days < 1:
            raise HTTPException(status_code=422, detail={
                "error": "invalid", "message": "days 需 >= 1"
            })
        row.days = item.days
        row.trigger = item.trigger
        row.enabled = item.enabled
    await db.commit()
    return {"data": "ok"}


# ── /keywords  (2026-09-14：趨勢關鍵字，單一來源 system_kv 'trend_keywords') ────
# 選材階段（services/selection.run_selection_stage）拿這份清單餵 LLM 分析趨勢 →
# 決定當天的曲風 DNA。原本只有 fallback 的 5 個泛用詞，也沒有讀寫端點。
# 順元要「每天固定產出、曲風輪替（讀書／睡眠／貓狗獨處／雨聲／鋼琴…）」，
# 由 Wealth8（mini）在每天建案前寫入當天主題 —— mini 不能 ssh 這台，所以開這支 API。

class KeywordsUpdate(BaseModel):
    keywords: List[str]


@router.get("/keywords")
async def get_keywords(db: AsyncSession = Depends(get_db)):
    from orchestrator.system_kv import get_json
    from orchestrator.services.selection import _FALLBACK_KEYWORDS
    kws = await get_json(db, "trend_keywords", None)
    return {"data": {"keywords": kws or _FALLBACK_KEYWORDS,
                     "source": "system_kv" if kws else "fallback"}}


@router.put("/keywords")
async def update_keywords(body: KeywordsUpdate, db: AsyncSession = Depends(get_db)):
    kws = [k.strip() for k in body.keywords if isinstance(k, str) and k.strip()]
    if not kws:
        raise HTTPException(status_code=422, detail={
            "error": "empty", "message": "keywords 不可為空"
        })
    if len(kws) > 30:
        raise HTTPException(status_code=422, detail={
            "error": "too_many", "message": "keywords 最多 30 個"
        })
    from orchestrator.system_kv import set_json
    await set_json(db, "trend_keywords", kws)
    await db.commit()
    return {"data": {"keywords": kws, "count": len(kws)}}


# ── /qc  (P1/S-022：自動判定門檻，單一來源 system_kv 'qc_thresholds') ──────────
# gate 與 QC 迴圈的數值門檻都讀這份；前端「自動判定門檻」表單（P6）讀寫此端點。

class QcThresholdsUpdate(BaseModel):
    lufs_min: float
    lufs_max: float
    deviation_max: float
    loop_score_min: float
    img_pass_score: float
    nurture_candidates: int
    # 09-14 新增門檻（給預設值，舊表單 PUT 不帶時退預設，不崩）
    clip_ratio_max: float = 0.001        # H-4：削波超標樣本比例上限
    segment_lufs_offset: float = -8.0    # H-5：功能段 LUFS 下限相對主體偏移


@router.get("/qc")
async def get_qc(db: AsyncSession = Depends(get_db)):
    from orchestrator.system_kv import get_qc_thresholds
    return {"data": await get_qc_thresholds(db)}


@router.put("/qc")
async def update_qc(body: QcThresholdsUpdate, db: AsyncSession = Depends(get_db)):
    if body.lufs_min >= body.lufs_max:
        raise HTTPException(status_code=422, detail={
            "error": "invalid_range", "message": "lufs_min 必須 < lufs_max"
        })
    if not (0.0 <= body.deviation_max <= 1.0):
        raise HTTPException(status_code=422, detail={
            "error": "out_of_range", "message": "deviation_max 需 0~1"
        })
    if not (0.0 <= body.loop_score_min <= 1.0):
        raise HTTPException(status_code=422, detail={
            "error": "out_of_range", "message": "loop_score_min 需 0~1"
        })
    if body.img_pass_score < 0 or body.nurture_candidates < 1:
        raise HTTPException(status_code=422, detail={
            "error": "out_of_range", "message": "img_pass_score≥0、nurture_candidates≥1"
        })
    if not (0.0 < body.clip_ratio_max < 0.1):
        raise HTTPException(status_code=422, detail={
            "error": "out_of_range", "message": "clip_ratio_max 需 0~0.1（開區間）"
        })
    if not (-20.0 <= body.segment_lufs_offset <= 0.0):
        raise HTTPException(status_code=422, detail={
            "error": "out_of_range", "message": "segment_lufs_offset 需 -20~0"
        })
    from orchestrator.system_kv import set_json
    await set_json(db, "qc_thresholds", body.dict())
    return {"data": body.dict()}


# ── /llm  (H-3/2026-09-14：LLM 選項，單一來源 system_kv 'llm_options') ─────────
# 目前唯一選項：純文字呼叫是否對 LM Studio 關思考（reasoning_effort:"none"）。
# 思考模型對結構化 JSON 會吃 max_tokens 導致截斷（J-0013）；預設關、可覆寫。

DEFAULT_LLM_OPTIONS = {"disable_reasoning_for_text": True}


class LlmOptionsUpdate(BaseModel):
    disable_reasoning_for_text: bool = True


@router.get("/llm")
async def get_llm(db: AsyncSession = Depends(get_db)):
    from orchestrator.system_kv import get_json
    stored = await get_json(db, "llm_options", {}) or {}
    return {"data": {**DEFAULT_LLM_OPTIONS, **stored}}


@router.put("/llm")
async def update_llm(body: LlmOptionsUpdate, db: AsyncSession = Depends(get_db)):
    from orchestrator.system_kv import set_json
    await set_json(db, "llm_options", body.dict())
    return {"data": body.dict()}
