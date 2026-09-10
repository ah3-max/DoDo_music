"""P5：片長建議 — suggest_length_min 純函式 + length_suggestion 路由組裝（fakes）。"""
from unittest.mock import AsyncMock

import pytest

from orchestrator.services import length as L
from orchestrator.services.length import suggest_length_min


def test_suggest_basic():
    assert suggest_length_min(600, 5) == 60        # 600×6/60=60
    assert suggest_length_min(300, 5) == 30
    assert suggest_length_min(0, 0) == 60          # fallback
    assert suggest_length_min(-1, 5) == 60


def test_suggest_clamped():
    assert suggest_length_min(60, 5) == 10         # 6 分 → 夾到下限 10
    assert suggest_length_min(100000, 5) == 180    # 夾到上限 180


@pytest.mark.asyncio
async def test_length_suggestion_reads_routes(monkeypatch):
    async def _route(task, db):
        return {"model_length_secs": 600 if task == "music" else 5}
    monkeypatch.setattr("orchestrator.routing.resolve_route", _route)
    r = await L.length_suggestion(AsyncMock())
    assert r["suggested_min"] == 60
    assert r["basis"]["music_model_secs"] == 600
    assert "fallback" not in r["basis"]["rule"]


@pytest.mark.asyncio
async def test_length_suggestion_fallback_on_routing_error(monkeypatch):
    from orchestrator.routing import RoutingError
    async def _route(task, db):
        raise RoutingError("no route")
    monkeypatch.setattr("orchestrator.routing.resolve_route", _route)
    r = await L.length_suggestion(AsyncMock())
    assert r["suggested_min"] == 60
    assert "fallback" in r["basis"]["rule"]
