"""
F1 時區修補驗收測試。
固定 tz-aware now，斷言 active_window / can_run 依「本地牆鐘」判定，而非 UTC。
台灣 = UTC+8：深夜 02:00 本地 → UTC 18:00 → 應落「離峰」；
            白天 14:00 本地 → UTC 06:00 → 應落「尖峰」。
"""
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from orchestrator.scheduler import TaskClass, active_window, can_run


def _make_window(name, start_str, end_str, levels):
    w = MagicMock()
    w.name = name
    from datetime import time
    h, m = start_str.split(":")
    w.start_time = time(int(h), int(m))
    h, m = end_str.split(":")
    w.end_time = time(int(h), int(m))
    w.allowed_levels = levels
    return w


WINDOWS = [
    _make_window("尖峰", "09:00", "22:00", ["cpu_light", "gpu_interactive"]),
    _make_window("中間", "22:00", "00:00", ["cpu_light", "gpu_interactive", "gpu_heavy"]),
    _make_window("離峰", "00:00", "09:00", ["cpu_light", "gpu_interactive", "gpu_heavy"]),
]


def _mock_db(windows):
    db = AsyncMock()
    result = MagicMock()
    result.scalars.return_value.all.return_value = windows
    db.execute = AsyncMock(return_value=result)
    return db


@pytest.mark.asyncio
async def test_tw_0200_is_offpeak():
    """台灣 02:00（UTC 18:00）→ 離峰 → gpu_heavy 允許。"""
    now_utc = datetime(2026, 6, 6, 18, 0, 0, tzinfo=timezone.utc)  # UTC 18:00 = TW 02:00
    db = _mock_db(WINDOWS)
    with patch("orchestrator.scheduler.settings") as mock_settings:
        mock_settings.timezone = "Asia/Taipei"
        window = await active_window(now_utc, db)
        assert window is not None
        assert window.name == "離峰"
        assert "gpu_heavy" in window.allowed_levels

        db2 = _mock_db(WINDOWS)
        result = await can_run(TaskClass.gpu_heavy, now_utc, db2)
        assert result is True


@pytest.mark.asyncio
async def test_tw_1400_is_peak():
    """台灣 14:00（UTC 06:00）→ 尖峰 → gpu_heavy 不允許。"""
    now_utc = datetime(2026, 6, 6, 6, 0, 0, tzinfo=timezone.utc)  # UTC 06:00 = TW 14:00
    db = _mock_db(WINDOWS)
    with patch("orchestrator.scheduler.settings") as mock_settings:
        mock_settings.timezone = "Asia/Taipei"
        window = await active_window(now_utc, db)
        assert window is not None
        assert window.name == "尖峰"
        assert "gpu_heavy" not in window.allowed_levels

        db2 = _mock_db(WINDOWS)
        result = await can_run(TaskClass.gpu_heavy, now_utc, db2)
        assert result is False
