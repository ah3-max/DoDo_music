"""H-7（2026-09-14）：每任務自帶關鍵字 + /api/config/keywords。

- jobs._clean_keywords：去空白/濾空/上限 30。
- selection._resolve_keywords：自帶優先、無自帶退全域（mock）。
- config /keywords：get 回全域/fallback、put 空 422、>30 422、正常 roundtrip。
"""
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from orchestrator.api.jobs import _clean_keywords
from orchestrator.services import selection as S


# ── _clean_keywords ──────────────────────────────────────────────────────

def test_clean_keywords_strips_and_filters():
    assert _clean_keywords(["  a ", "", "  ", "b", 3, None]) == ["a", "b"]


def test_clean_keywords_none():
    assert _clean_keywords(None) == []


def test_clean_keywords_caps_at_30():
    out = _clean_keywords([f"k{i}" for i in range(50)])
    assert len(out) == 30
    assert out[0] == "k0" and out[-1] == "k29"


# ── selection._resolve_keywords ──────────────────────────────────────────

class _Job:
    def __init__(self, gate_state):
        self.gate_state = gate_state
        self.id = "J-0001"


@pytest.mark.asyncio
async def test_resolve_keywords_prefers_own(monkeypatch):
    called = {"global": False}

    async def _global(db):
        called["global"] = True
        return ["GLOBAL"]

    monkeypatch.setattr(S, "_load_keywords", _global)
    kws, is_own = await S._resolve_keywords(_Job({"_keywords": ["own1", "own2"]}), None)
    assert kws == ["own1", "own2"] and is_own is True
    assert called["global"] is False           # 有自帶 → 不查全域


@pytest.mark.asyncio
async def test_resolve_keywords_falls_back_to_global(monkeypatch):
    async def _global(db):
        return ["GLOBAL"]

    monkeypatch.setattr(S, "_load_keywords", _global)
    for gate in ({}, None, {"_keywords": []}, {"_keywords": ["", "  "]}):
        kws, is_own = await S._resolve_keywords(_Job(gate), None)
        assert kws == ["GLOBAL"] and is_own is False


# ── config /keywords ─────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_get_keywords_fallback_when_unset(monkeypatch):
    from orchestrator.api import config as C

    async def _get_json(db, key, default=None):
        return None

    monkeypatch.setattr("orchestrator.system_kv.get_json", _get_json)
    r = await C.get_keywords(AsyncMock())
    assert r["data"]["source"] == "fallback"
    assert r["data"]["keywords"] == S._FALLBACK_KEYWORDS


@pytest.mark.asyncio
async def test_get_keywords_from_system_kv(monkeypatch):
    from orchestrator.api import config as C

    async def _get_json(db, key, default=None):
        return ["daily theme"]

    monkeypatch.setattr("orchestrator.system_kv.get_json", _get_json)
    r = await C.get_keywords(AsyncMock())
    assert r["data"]["source"] == "system_kv"
    assert r["data"]["keywords"] == ["daily theme"]


@pytest.mark.asyncio
async def test_put_keywords_rejects_empty():
    from orchestrator.api.config import KeywordsUpdate, update_keywords
    with pytest.raises(HTTPException) as ei:
        await update_keywords(KeywordsUpdate(keywords=["", "  "]), AsyncMock())
    assert ei.value.status_code == 422


@pytest.mark.asyncio
async def test_put_keywords_rejects_over_30():
    from orchestrator.api.config import KeywordsUpdate, update_keywords
    body = KeywordsUpdate(keywords=[f"k{i}" for i in range(31)])
    with pytest.raises(HTTPException) as ei:
        await update_keywords(body, AsyncMock())
    assert ei.value.status_code == 422


@pytest.mark.asyncio
async def test_put_keywords_valid_roundtrips(monkeypatch):
    from orchestrator.api.config import KeywordsUpdate, update_keywords

    saved = {}

    async def _set_json(db, key, value):
        saved[key] = value

    monkeypatch.setattr("orchestrator.system_kv.set_json", _set_json)
    db = AsyncMock()
    r = await update_keywords(KeywordsUpdate(keywords=[" rainy piano ", "sleep"]), db)
    assert r["data"]["keywords"] == ["rainy piano", "sleep"]
    assert r["data"]["count"] == 2
    assert saved["trend_keywords"] == ["rainy piano", "sleep"]
