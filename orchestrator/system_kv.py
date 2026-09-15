"""system_kv 通用 KV 設定的單一存取點（取代各處 raw SQL）。"""
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.models.db import SystemKv

# Gate 三模式預設（唯一定義處；D-021）
DEFAULT_GATES = {"dna": "off", "img": "off", "music": "off", "upload": "manual"}

# 自動判定門檻（唯一定義處；P1/S-022）。所有 auto gate 與 QC 迴圈的數值門檻都讀這裡，
# 不在程式各處留常數（gates.py 舊 DEVIATION_MAX 已改讀此表）。存於 system_kv key
# 'qc_thresholds'，前端「自動判定門檻」表單（P5/P6）與 /api/config/qc 讀寫同一份。
#   lufs_min/lufs_max     ：integrated loudness 合格區間（LUFS）
#   deviation_max         ：功能段/候選對錨點 BPM 偏離上限（比例）
#   loop_score_min        ：可循環性下限（0~1；D6，P3 選錨點用）
#   img_pass_score        ：評審整批達標的最高分下限（P2）
#   nurture_candidates    ：育成入圍候選數（P3）
#   clip_ratio_max        ：削波判準——超標樣本（|amp|>0.99）比例上限；ACE-Step mp3
#                           解碼 inter-sample peak 微超 1.0 屬正常，單點超標不算削波
#                           （H-4/2026-09-14；原寫死 0.001，改進門檻表單一來源）
#   segment_lufs_offset   ：功能段（intro/outro/contrast）LUFS 下限相對主體的偏移；
#                           這些段設計上就較安靜，用主體下限判必死（H-5/2026-09-14）
DEFAULT_QC_THRESHOLDS = {
    "lufs_min": -24.0,
    "lufs_max": -9.0,
    "deviation_max": 0.10,
    "loop_score_min": 0.70,
    "img_pass_score": 6.0,
    "nurture_candidates": 2,
    "clip_ratio_max": 0.001,
    "segment_lufs_offset": -8.0,
}


async def get_qc_thresholds(db: AsyncSession) -> dict:
    """讀 qc_thresholds，缺鍵以 DEFAULT_QC_THRESHOLDS 補齊（避免舊資料缺新鍵時 KeyError）。"""
    stored = await get_json(db, "qc_thresholds", {}) or {}
    return {**DEFAULT_QC_THRESHOLDS, **stored}


async def get_json(db: AsyncSession, key: str, default: Any = None) -> Any:
    row = (await db.execute(select(SystemKv).where(SystemKv.key == key))).scalar_one_or_none()
    if row is None:
        return default
    try:
        return json.loads(row.value)
    except (json.JSONDecodeError, TypeError):
        return default


async def set_json(db: AsyncSession, key: str, value: Any) -> None:
    row = (await db.execute(select(SystemKv).where(SystemKv.key == key))).scalar_one_or_none()
    if row is None:
        db.add(SystemKv(key=key, value=json.dumps(value)))
    else:
        row.value = json.dumps(value)
    await db.commit()
