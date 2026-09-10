"""P2：互動重生 / 設為冠軍端點 + 背景 worker（純 fake，不需 PG）。"""
import asyncio
import os
from types import SimpleNamespace

import pytest

from orchestrator.api import jobs as J


class _ExecResult:
    def __init__(self, one=None):
        self._one = one
    def scalar_one_or_none(self):
        return self._one


class _FakeDB:
    def __init__(self, results):
        self._results = list(results)   # 依序回應 execute
        self.added = []
    async def execute(self, *a, **k):
        return self._results.pop(0) if self._results else _ExecResult()
    def add(self, obj): self.added.append(obj)
    async def commit(self): pass


@pytest.mark.asyncio
async def test_regenerate_rejects_render_job(monkeypatch):
    job = SimpleNamespace(id="J-0001", status="render", project_dir="/tmp")
    asset = SimpleNamespace(id="a1", job_id="J-0001", type="image", meta={})

    async def _job404(jid, db): return job
    monkeypatch.setattr(J, "_get_job_or_404", _job404)
    db = _FakeDB([_ExecResult(asset)])
    with pytest.raises(J.HTTPException) as ei:
        await J.regenerate_asset("J-0001", "a1", db)
    assert ei.value.status_code == 409


@pytest.mark.asyncio
async def test_regenerate_awaiting_returns_202(monkeypatch):
    job = SimpleNamespace(id="J-0001", status="awaiting", project_dir="/tmp")
    asset = SimpleNamespace(id="a1", job_id="J-0001", type="image", meta={})

    async def _job404(jid, db): return job
    monkeypatch.setattr(J, "_get_job_or_404", _job404)

    spawned = []
    def _fake_create_task(coro):
        spawned.append(coro)
        coro.close()   # 不真跑，避免背景副作用
        return SimpleNamespace()
    monkeypatch.setattr(asyncio, "create_task", _fake_create_task)

    db = _FakeDB([_ExecResult(asset)])
    r = await J.regenerate_asset("J-0001", "a1", db)
    assert r["data"]["status"] == "rendering"
    assert r["data"]["asset_id_new"]
    assert len(spawned) == 1


@pytest.mark.asyncio
async def test_select_sets_single_winner(monkeypatch):
    job = SimpleNamespace(id="J-0001", status="awaiting", project_dir="/tmp")
    asset = SimpleNamespace(id="a1", job_id="J-0001", type="image",
                            is_winner=False, is_rejected=True, status="candidate")

    async def _job404(jid, db): return job
    monkeypatch.setattr(J, "_get_job_or_404", _job404)

    # execute: 1) 查 asset 2) update 清 winner
    db = _FakeDB([_ExecResult(asset), _ExecResult()])
    r = await J.select_asset("J-0001", "a1", db)
    assert r["data"]["is_winner"] is True
    assert asset.is_winner is True
    assert asset.is_rejected is False
    assert asset.status == "selected"


@pytest.mark.asyncio
async def test_regen_worker_creates_new_and_rejects_old(monkeypatch, tmp_path):
    from tests.support_s13_16 import FakeComfy
    proj = tmp_path / "proj"
    (proj / "candidates").mkdir(parents=True)
    job = SimpleNamespace(id="J-0001", status="awaiting", project_dir=str(proj))
    old = SimpleNamespace(id="a1", job_id="J-0001", type="image", variant_index=0,
                          meta={"positive": "p", "negative": "n"}, is_rejected=False)

    db = _FakeDB([_ExecResult(job), _ExecResult(old)])

    class _Ctx:
        async def __aenter__(self): return db
        async def __aexit__(self, *a): return False
    monkeypatch.setattr("orchestrator.models.session.AsyncSessionLocal", lambda: _Ctx())

    async def _route(t, d):
        return {"endpoint": "http://x", "workflow_json": {
            "1": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
            "2": {"class_type": "KSampler", "inputs": {"seed": 0}}}}
    monkeypatch.setattr("orchestrator.routing.resolve_route", _route)

    comfy = FakeComfy()
    monkeypatch.setattr("orchestrator.clients.comfy.get_comfy_client", lambda: comfy)

    class _Gov:
        def acquire(self, *a, **k):
            class _C:
                async def __aenter__(s): return None
                async def __aexit__(s, *x): return False
            return _C()
    monkeypatch.setattr("orchestrator.resources.get_governor", lambda: _Gov())

    await J._regen_worker("J-0001", "a1", "new1")
    assert comfy._n == 1                      # FakeComfy 被呼叫一次
    assert old.is_rejected is True
    new_assets = [a for a in db.added if getattr(a, "id", None) == "new1"]
    assert len(new_assets) == 1
    assert new_assets[0].status == "candidate"
