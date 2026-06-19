from datetime import datetime, time, timezone

import pytest
from orchestrator import scheduler
from orchestrator.scheduler import TaskClass, can_run, _time_in_window


def test_window_normal():
    assert _time_in_window(time(12, 0), time(9, 0), time(22, 0)) is True
    assert _time_in_window(time(8, 0), time(9, 0), time(22, 0)) is False
    assert _time_in_window(time(22, 0), time(9, 0), time(22, 0)) is False  # end 不含
    assert _time_in_window(time(9, 0), time(9, 0), time(22, 0)) is True    # start 含


def test_window_cross_midnight():
    assert _time_in_window(time(23, 0), time(22, 0), time(2, 0)) is True
    assert _time_in_window(time(1, 0), time(22, 0), time(2, 0)) is True
    assert _time_in_window(time(0, 0), time(22, 0), time(2, 0)) is True
    assert _time_in_window(time(2, 0), time(22, 0), time(2, 0)) is False   # end 不含
    assert _time_in_window(time(21, 0), time(22, 0), time(2, 0)) is False


async def test_cpu_and_interactive_always_allowed():
    now = datetime.now(timezone.utc)
    assert await can_run(TaskClass.cpu_light, now, db=None) is True
    assert await can_run(TaskClass.gpu_interactive, now, db=None) is True


class _FakeWindow:
    def __init__(self, name, levels):
        self.name, self.allowed_levels = name, levels


async def test_gpu_heavy_gated_by_window(monkeypatch):
    now = datetime.now(timezone.utc)

    async def peak(now, db):
        return _FakeWindow("尖峰", ["cpu_light", "gpu_interactive"])

    async def offpeak(now, db):
        return _FakeWindow("離峰", ["cpu_light", "gpu_interactive", "gpu_heavy"])

    monkeypatch.setattr(scheduler, "active_window", peak)
    assert await can_run(TaskClass.gpu_heavy, now, db=None) is False
    monkeypatch.setattr(scheduler, "active_window", offpeak)
    assert await can_run(TaskClass.gpu_heavy, now, db=None) is True


def test_queue_depth_excludes_uploaded():
    """佇列深度排除集合含 uploaded（終態不佔深度，D-041），且仍含 ready/archived。"""
    from orchestrator.scheduler import _QUEUE_DEPTH_EXCLUDE
    assert "uploaded" in _QUEUE_DEPTH_EXCLUDE
    assert "ready" in _QUEUE_DEPTH_EXCLUDE
    assert "archived" in _QUEUE_DEPTH_EXCLUDE
