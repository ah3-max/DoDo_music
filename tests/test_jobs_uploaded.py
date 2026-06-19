"""
S-028 follow-up（D-041 / FR-014）：POST /api/jobs/{id}/uploaded 轉終態測試。

守：按「上傳完成」→ status=uploaded 且 uploaded_at 設定；重複呼叫 idempotent
（早退、不改值、不再 commit）。沿用 test_statemachine_gate 的 MagicMock job + AsyncMock db 風格。
"""
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from orchestrator.api.jobs import mark_uploaded


def _job_db(job):
    """包成 _get_job_or_404 取得 job 的 db mock（execute → scalar_one_or_none → job）。"""
    result = MagicMock()
    result.scalar_one_or_none.return_value = job
    db = AsyncMock()
    db.execute = AsyncMock(return_value=result)
    return db


@pytest.mark.asyncio
async def test_mark_uploaded_sets_status_and_timestamp():
    """首次標記：status→uploaded、uploaded_at 設定、commit 一次。"""
    job = MagicMock()
    job.id = "J-0001"
    job.status = "ready"
    job.uploaded_at = None

    db = _job_db(job)
    out = await mark_uploaded("J-0001", db)

    assert job.status == "uploaded"            # D-041：轉終態，待上傳語意單一
    assert isinstance(job.uploaded_at, datetime)
    db.commit.assert_awaited_once()
    assert out["data"]["id"] == "J-0001"
    assert out["data"]["uploaded_at"] is not None


@pytest.mark.asyncio
async def test_mark_uploaded_idempotent():
    """已上傳再呼叫：早退、不改值、不再 commit（idempotent）。"""
    prior = datetime(2026, 6, 18, 3, 0, tzinfo=timezone.utc)
    job = MagicMock()
    job.id = "J-0001"
    job.status = "uploaded"
    job.uploaded_at = prior

    db = _job_db(job)
    out = await mark_uploaded("J-0001", db)

    assert job.uploaded_at == prior            # 未重設
    assert job.status == "uploaded"            # 未變動
    db.commit.assert_not_called()              # 早退、不再寫入
    assert out["data"]["uploaded_at"] == prior.isoformat()
