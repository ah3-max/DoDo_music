"""P6/Bug D：_job_row stage 顯示夾界（不再 8/7 · ?）。"""
from types import SimpleNamespace
from datetime import datetime, timezone

from orchestrator.api.jobs import _job_row


def _job(stage, status="queue"):
    now = datetime.now(timezone.utc)
    return SimpleNamespace(
        id="J-0001", title="T", length_target_min=60, stage=stage, status=status,
        priority=0, gate_state={}, uploaded_at=None, error_reason=None,
        project_dir="/x", created_at=now, updated_at=now,
    )


def test_stage_within_range():
    r = _job_row(_job(2))
    assert r["stage_name"] == "生圖選圖"
    assert r["stage_display"] == 3
    assert r["stage_total"] == 7


def test_stage_over_range_clamped():
    r = _job_row(_job(7, status="ready"))    # 第6站完成後 +1 → 7
    assert r["stage_name"] != "?"
    assert r["stage_display"] == 7           # 夾在 7/7
    assert r["stage_name"] == "待上傳"
