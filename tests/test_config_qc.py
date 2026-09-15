"""P1：/api/config/qc 端點（門檻）單元測 — 驗證邏輯 + 預設回填（不需 PG）。"""
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from orchestrator.api.config import QcThresholdsUpdate, get_qc, update_qc
from orchestrator.system_kv import DEFAULT_QC_THRESHOLDS

_VALID = dict(lufs_min=-24.0, lufs_max=-9.0, deviation_max=0.10,
              loop_score_min=0.70, img_pass_score=6.0, nurture_candidates=2)


def _db_kv_none():
    """假 db：system_kv 查無 → get_json 回 default。"""
    res = MagicMock()
    res.scalar_one_or_none.return_value = None
    db = AsyncMock()
    db.execute = AsyncMock(return_value=res)
    return db


@pytest.mark.asyncio
async def test_get_qc_returns_defaults_when_empty():
    r = await get_qc(_db_kv_none())
    assert r["data"] == DEFAULT_QC_THRESHOLDS


@pytest.mark.asyncio
async def test_put_qc_rejects_inverted_lufs():
    body = QcThresholdsUpdate(**{**_VALID, "lufs_min": -5.0, "lufs_max": -9.0})
    with pytest.raises(HTTPException) as ei:
        await update_qc(body, _db_kv_none())
    assert ei.value.status_code == 422


@pytest.mark.asyncio
async def test_put_qc_rejects_bad_deviation():
    body = QcThresholdsUpdate(**{**_VALID, "deviation_max": 1.5})
    with pytest.raises(HTTPException) as ei:
        await update_qc(body, _db_kv_none())
    assert ei.value.status_code == 422


@pytest.mark.asyncio
async def test_put_qc_valid_roundtrips_payload():
    db = _db_kv_none()
    r = await update_qc(QcThresholdsUpdate(**_VALID), db)
    assert r["data"]["lufs_min"] == -24.0
    assert r["data"]["nurture_candidates"] == 2


# H-4/H-5（2026-09-14）：新增 clip_ratio_max / segment_lufs_offset 門檻與驗證。

def test_new_thresholds_have_defaults_and_get_returns_them():
    # 舊 payload 不帶新鍵仍可建（給預設），且預設值進 DEFAULT_QC_THRESHOLDS。
    body = QcThresholdsUpdate(**_VALID)
    assert body.clip_ratio_max == 0.001
    assert body.segment_lufs_offset == -8.0
    assert DEFAULT_QC_THRESHOLDS["clip_ratio_max"] == 0.001
    assert DEFAULT_QC_THRESHOLDS["segment_lufs_offset"] == -8.0


@pytest.mark.asyncio
async def test_put_qc_rejects_bad_clip_ratio():
    for bad in (0.0, 0.1, 0.5, -0.01):
        body = QcThresholdsUpdate(**{**_VALID, "clip_ratio_max": bad})
        with pytest.raises(HTTPException) as ei:
            await update_qc(body, _db_kv_none())
        assert ei.value.status_code == 422


@pytest.mark.asyncio
async def test_put_qc_rejects_bad_segment_offset():
    for bad in (-20.5, 0.5, 1.0):
        body = QcThresholdsUpdate(**{**_VALID, "segment_lufs_offset": bad})
        with pytest.raises(HTTPException) as ei:
            await update_qc(body, _db_kv_none())
        assert ei.value.status_code == 422


@pytest.mark.asyncio
async def test_put_qc_accepts_new_thresholds():
    db = _db_kv_none()
    r = await update_qc(
        QcThresholdsUpdate(**{**_VALID, "clip_ratio_max": 0.005,
                              "segment_lufs_offset": -6.0}), db)
    assert r["data"]["clip_ratio_max"] == 0.005
    assert r["data"]["segment_lufs_offset"] == -6.0
