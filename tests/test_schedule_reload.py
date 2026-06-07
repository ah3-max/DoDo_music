"""
F3 排程設定改了即時生效驗收測試。
斷言 PUT /api/config/schedule 呼叫後，SchedulerService.reload() 有被呼叫。
"""
import pytest
from unittest.mock import AsyncMock, MagicMock, patch


@pytest.mark.asyncio
async def test_update_schedule_calls_reload():
    """update_schedule 必須在 commit 後呼叫 scheduler.reload()。"""
    from orchestrator.api.config import update_schedule, ScheduleUpdate

    # Mock DB row
    mock_row = MagicMock()
    mock_row.enabled = True
    mock_row.daily_time = MagicMock()
    mock_row.max_queue_depth = 5

    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = mock_row

    db = AsyncMock()
    db.execute = AsyncMock(return_value=mock_result)

    mock_scheduler = AsyncMock()
    mock_scheduler.reload = AsyncMock()

    body = ScheduleUpdate(enabled=False, daily_time="03:00", max_queue_depth=5)

    # get_scheduler_service 是 lazy import（在函式內），patch scheduler 模組本身
    with patch("orchestrator.scheduler.get_scheduler_service", return_value=mock_scheduler):
        await update_schedule(body, db)

    mock_scheduler.reload.assert_called_once()
