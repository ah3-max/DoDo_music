"""P-A G-02（2026-09-15）：PATCH /api/jobs/{id} error→queue 視為重試，清停損計數；
paused→queue 不清。"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from orchestrator.stoploss import StoplossManager


def _job(status, gate_state):
    now = SimpleNamespace(isoformat=lambda: "2026-09-15T00:00:00+00:00")
    return SimpleNamespace(
        id="J-0009", title="t", length_target_min=60, stage=4, status=status,
        priority=1, gate_state=gate_state, uploaded_at=None, error_reason="x",
        project_dir="/tmp/p", created_at=now, updated_at=now,
    )


def _job_db(job):
    result = MagicMock()
    result.scalar_one_or_none.return_value = job
    db = AsyncMock()
    db.execute = AsyncMock(return_value=result)
    return db


@pytest.mark.asyncio
async def test_patch_error_to_queue_clears_stoploss(monkeypatch):
    from orchestrator.api.jobs import patch_job, JobPatch
    from orchestrator import stoploss as SL

    mgr = StoplossManager()
    mgr.tick("J-0009", "qc", scope="intro")
    monkeypatch.setattr(SL, "get_stoploss_manager", lambda: mgr)

    job = _job("error", {"_stoploss": {"qc:intro": {"iterations": 3, "started_at": None}},
                         "img": "approved"})
    await patch_job("J-0009", JobPatch(status="queue"), _job_db(job))

    assert job.status == "queue"
    assert "_stoploss" not in job.gate_state          # 持久化計數清掉
    assert job.gate_state.get("img") == "approved"    # 其他 gate 狀態保留
    assert mgr.get_state("J-0009", "qc", "intro").iterations == 0   # 記憶體清掉


@pytest.mark.asyncio
async def test_patch_paused_to_queue_keeps_stoploss(monkeypatch):
    from orchestrator.api.jobs import patch_job, JobPatch
    from orchestrator import stoploss as SL

    mgr = StoplossManager()
    monkeypatch.setattr(SL, "get_stoploss_manager", lambda: mgr)

    job = _job("paused", {"_stoploss": {"qc:intro": {"iterations": 1, "started_at": None}}})
    await patch_job("J-0009", JobPatch(status="queue"), _job_db(job))

    assert job.status == "queue"
    assert "_stoploss" in job.gate_state              # 暫停恢復不清
