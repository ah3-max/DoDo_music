"""P-B（2026-09-15）後端四項：
  G-06 GET /captions、G-09 rebuild 背景化(202/鎖)+cover 去重/notify、G-14 patch refresh。
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from orchestrator.api import jobs as J


class _ExecResult:
    def __init__(self, one=None, many=None):
        self._one = one
        self._many = many or []

    def scalar_one_or_none(self):
        return self._one

    def scalars(self):
        return SimpleNamespace(all=lambda: self._many,
                               first=lambda: (self._many[0] if self._many else None))


class _FakeDB:
    def __init__(self, results):
        self._r = list(results)
        self.added = []
        self.commits = 0

    async def execute(self, *a, **k):
        return self._r.pop(0) if self._r else _ExecResult()

    def add(self, o):
        self.added.append(o)

    async def commit(self):
        self.commits += 1

    async def refresh(self, o):
        pass


# ── G-06：GET /captions ──────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_get_captions_404_when_no_dna(monkeypatch):
    async def _job404(jid, db):
        return SimpleNamespace(id="J-1", title="T")
    monkeypatch.setattr(J, "_get_job_or_404", _job404)
    with pytest.raises(J.HTTPException) as ei:
        await J.get_captions("J-1", _FakeDB([_ExecResult(one=None)]))
    assert ei.value.status_code == 404


@pytest.mark.asyncio
async def test_get_captions_returns_current_and_resolved(monkeypatch):
    async def _job404(jid, db):
        return SimpleNamespace(id="J-1", title="標題")
    monkeypatch.setattr(J, "_get_job_or_404", _job404)
    dna = SimpleNamespace(captions={"intro": "早安"})
    r = await J.get_captions("J-1", _FakeDB([_ExecResult(one=dna)]))
    assert r["data"]["captions"] == {"intro": "早安"}
    assert r["data"]["resolved"] == {"intro": "早安", "outro": "Thanks for listening"}


# ── G-09：rebuild 端點背景化（202 + render 鎖）────────────────────────────

@pytest.mark.asyncio
async def test_rebuild_endpoint_returns_202_and_locks(monkeypatch):
    job = SimpleNamespace(id="J-1", status="ready")

    async def _job404(jid, db):
        return job
    monkeypatch.setattr(J, "_get_job_or_404", _job404)

    created = []

    def _fake_create_task(coro):
        created.append(coro)
        coro.close()        # 不真的跑 worker，避免副作用/警告
        return None
    monkeypatch.setattr("asyncio.create_task", _fake_create_task)

    r = await J.rebuild_captions("J-1", _FakeDB([]))
    assert r["data"]["status"] == "rendering"
    assert job.status == "render"          # 上鎖：重複呼叫會落 409
    assert len(created) == 1


@pytest.mark.asyncio
async def test_rebuild_endpoint_409_when_render(monkeypatch):
    async def _job404(jid, db):
        return SimpleNamespace(id="J-1", status="render")
    monkeypatch.setattr(J, "_get_job_or_404", _job404)
    with pytest.raises(J.HTTPException) as ei:
        await J.rebuild_captions("J-1", _FakeDB([]))
    assert ei.value.status_code == 409


# ── G-09：run_package_stage cover 去重 + notify 閘門 ──────────────────────

@pytest.mark.asyncio
async def test_package_dedups_cover_and_gates_notify(monkeypatch, tmp_path):
    from orchestrator.services import packaging as P

    job = SimpleNamespace(id="J-1", title="T", project_dir=str(tmp_path))
    cov1 = SimpleNamespace(is_winner=True, status="selected")
    cov2 = SimpleNamespace(is_winner=True, status="selected")
    # execute 序：winner_img、final_video、dna、existing_covers
    db = _FakeDB([_ExecResult(one=None), _ExecResult(one=None), _ExecResult(one=None),
                  _ExecResult(many=[cov1, cov2])])

    monkeypatch.setattr(P, "_make_cover_blank", lambda dest, text: None)
    notified = []

    async def _notify(j):
        notified.append(j)
    monkeypatch.setattr(P, "_notify", _notify)

    ok = await P.run_package_stage(job, db, notify=False)
    assert ok is True
    assert cov1.is_winner is False and cov2.is_winner is False     # 舊 cover 降級
    new_win = [a for a in db.added
               if getattr(a, "type", None) == "cover" and a.is_winner]
    assert len(new_win) == 1                                        # 只留一筆 winner
    assert notified == []                                          # notify=False 不通知


@pytest.mark.asyncio
async def test_package_notifies_when_enabled(monkeypatch, tmp_path):
    from orchestrator.services import packaging as P

    job = SimpleNamespace(id="J-1", title="T", project_dir=str(tmp_path))
    db = _FakeDB([_ExecResult(one=None), _ExecResult(one=None), _ExecResult(one=None),
                  _ExecResult(many=[])])
    monkeypatch.setattr(P, "_make_cover_blank", lambda dest, text: None)
    notified = []

    async def _notify(j):
        notified.append(j)
    monkeypatch.setattr(P, "_notify", _notify)

    await P.run_package_stage(job, db, notify=True)
    assert notified == [job]


# ── G-14：patch_job commit 後 refresh（不再 MissingGreenlet 500）────────────

@pytest.mark.asyncio
async def test_patch_priority_refreshes_and_returns(monkeypatch):
    now = SimpleNamespace(isoformat=lambda: "2026-09-15T00:00:00+00:00")
    job = SimpleNamespace(id="J-1", title="t", length_target_min=60, stage=2,
                          status="queue", priority=1, gate_state={}, uploaded_at=None,
                          error_reason=None, project_dir="/tmp/p",
                          created_at=now, updated_at=now)
    result = MagicMock()
    result.scalar_one_or_none.return_value = job
    db = AsyncMock()
    db.execute = AsyncMock(return_value=result)

    r = await J.patch_job("J-1", J.JobPatch(priority=5), db)
    assert job.priority == 5
    assert r["data"]["priority"] == 5
    db.refresh.assert_awaited_once()          # G-14：commit 後 refresh 補齊屬性
