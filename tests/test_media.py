"""
媒體 serve 端點單元測（Part 1 媒體預覽 / FR-070 / D-C）。

涵蓋 orchestrator/api/jobs.py 的媒體端點：
  - _media_type：副檔名 → MIME 對照（含未知回 octet-stream）
  - _resolve_under：防 `..` 路徑遍歷（真實路徑須落在 base 之下）
  - get_asset_media：歸屬驗證（asset 屬於 job）、遍歷被擋、檔不存在(media_gone)、
    happy path 回 FileResponse + 正確 media_type
  - get_ready_media：name 白名單、happy path、缺檔 media_gone

純路徑/MIME 邏輯不需 DB；端點用 MagicMock job/asset + AsyncMock db（execute
side_effect 依序回 job、asset），happy path 用 tmp 實體檔。沿用 test_jobs_uploaded 風格。
"""
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from fastapi.responses import FileResponse

from orchestrator.api.jobs import (
    _media_type, _resolve_under, get_asset_media, get_ready_media,
)


# ── 純函式 ───────────────────────────────────────────────────────────────────

def test_media_type_mapping():
    assert _media_type("a/b/c.png") == "image/png"
    assert _media_type("x.JPG") == "image/jpeg"          # 大小寫不敏感
    assert _media_type("clip.mp4") == "video/mp4"
    assert _media_type("song.mp3") == "audio/mpeg"
    assert _media_type("copy.json") == "application/json"
    assert _media_type("weird.xyz") == "application/octet-stream"


def test_resolve_under_blocks_traversal(tmp_path):
    base = tmp_path / "proj"
    base.mkdir()
    ok, _ = _resolve_under(str(base), str(base / "candidates" / "x.png"))
    assert ok
    # `..` 逃出 base → 擋
    bad, _ = _resolve_under(str(base), str(base / ".." / "secret.png"))
    assert not bad
    # 絕對路徑指向 base 外 → 擋
    bad2, _ = _resolve_under(str(base), "/etc/passwd")
    assert not bad2


# ── 端點 mock 工具 ───────────────────────────────────────────────────────────

_SENTINEL = object()


def _result(obj):
    r = MagicMock()
    r.scalar_one_or_none.return_value = obj
    return r


def _db_for(job, asset=_SENTINEL):
    """db.execute 依序回 job（_get_job_or_404）、asset（若提供）。"""
    results = [_result(job)]
    if asset is not _SENTINEL:
        results.append(_result(asset))
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=results)
    return db


def _job(tmp_path):
    job = MagicMock()
    job.id = "J-0001"
    job.status = "render"
    job.project_dir = str(tmp_path)
    return job


# ── get_asset_media ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_asset_media_happy_path_returns_fileresponse(tmp_path):
    cand = tmp_path / "candidates"
    cand.mkdir()
    f = cand / "x.png"
    f.write_bytes(b"\x89PNG\r\n")
    job = _job(tmp_path)
    asset = MagicMock(); asset.path = str(f)

    resp = await get_asset_media("J-0001", "A-1", _db_for(job, asset))
    assert isinstance(resp, FileResponse)
    assert resp.media_type == "image/png"


@pytest.mark.asyncio
async def test_asset_media_404_when_not_belong(tmp_path):
    """asset 不存在 / 不屬於此 job → 404 not_found。"""
    job = _job(tmp_path)
    with pytest.raises(HTTPException) as ei:
        await get_asset_media("J-0001", "A-x", _db_for(job, None))
    assert ei.value.status_code == 404
    assert ei.value.detail["error"] == "not_found"


@pytest.mark.asyncio
async def test_asset_media_blocks_traversal(tmp_path):
    """asset.path 落在 project_dir 之外（防遍歷）→ 404，不洩漏路徑。"""
    job = _job(tmp_path)
    asset = MagicMock(); asset.path = "/etc/passwd"
    with pytest.raises(HTTPException) as ei:
        await get_asset_media("J-0001", "A-1", _db_for(job, asset))
    assert ei.value.status_code == 404


@pytest.mark.asyncio
async def test_asset_media_media_gone_when_file_missing(tmp_path):
    """路徑合法但檔不存在（retention 已清）→ 404 media_gone。"""
    job = _job(tmp_path)
    asset = MagicMock(); asset.path = str(tmp_path / "candidates" / "gone.png")
    with pytest.raises(HTTPException) as ei:
        await get_asset_media("J-0001", "A-1", _db_for(job, asset))
    assert ei.value.status_code == 404
    assert ei.value.detail["error"] == "media_gone"


# ── get_ready_media ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_ready_media_rejects_non_whitelisted_name(tmp_path):
    job = _job(tmp_path)
    with pytest.raises(HTTPException) as ei:
        await get_ready_media("J-0001", "../secret.env", _db_for(job))
    assert ei.value.status_code == 404


@pytest.mark.asyncio
async def test_ready_media_happy_path(tmp_path):
    ready = tmp_path / "ready"
    ready.mkdir()
    (ready / "final.mp4").write_bytes(b"\x00\x00\x00")
    job = _job(tmp_path)
    resp = await get_ready_media("J-0001", "final.mp4", _db_for(job))
    assert isinstance(resp, FileResponse)
    assert resp.media_type == "video/mp4"


@pytest.mark.asyncio
async def test_ready_media_media_gone_when_missing(tmp_path):
    job = _job(tmp_path)
    with pytest.raises(HTTPException) as ei:
        await get_ready_media("J-0001", "cover.jpg", _db_for(job))
    assert ei.value.status_code == 404
    assert ei.value.detail["error"] == "media_gone"
