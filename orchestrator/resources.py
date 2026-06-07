"""
資源治理：並發上限 + 用量管控 + 看門狗（S-008 / D-031 / FR-007 / FR-008）。

- 每個資源類別（cpu_light / gpu_interactive / gpu_heavy）各有並發上限。
- 超限任務排隊等待（不拒絕，不卡死）。
- 看門狗：每個受管理 Task 帶逾時；卡死/逾時自動取消、釋放 slot、標 error。
- 一鍵釋放：release_all() 取消所有進行中任務並清空 slot。
"""
import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Coroutine, Dict, Optional

logger = logging.getLogger(__name__)

# 預設上限（可由 Dashboard API 動態調整，這裡為啟動預設值）
_DEFAULT_LIMITS: Dict[str, int] = {
    "cpu_light": 8,
    "gpu_interactive": 2,
    "gpu_heavy": 2,
}


@dataclass
class ManagedTask:
    task_class: str
    job_id: str
    task: asyncio.Task
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    timeout_secs: Optional[float] = None


class ResourceGovernor:
    """
    全域資源治理器（行程內單例）。

    使用方式：
        async with governor.acquire("gpu_heavy", job_id="J-0001", timeout=600):
            await do_heavy_work()
    """

    def __init__(self):
        self._limits: Dict[str, int] = dict(_DEFAULT_LIMITS)
        self._semaphores: Dict[str, asyncio.Semaphore] = {}
        self._active: Dict[str, ManagedTask] = {}   # task_name → ManagedTask
        self._lock = asyncio.Lock()

    def _get_semaphore(self, task_class: str) -> asyncio.Semaphore:
        if task_class not in self._semaphores:
            limit = self._limits.get(task_class, 4)
            self._semaphores[task_class] = asyncio.Semaphore(limit)
        return self._semaphores[task_class]

    def set_limit(self, task_class: str, limit: int):
        """動態調整上限（Dashboard 變更後呼叫）。"""
        self._limits[task_class] = limit
        # 重建 semaphore（下一個 acquire 生效）
        if task_class in self._semaphores:
            del self._semaphores[task_class]
        logger.info("Resource limit updated: %s → %d", task_class, limit)

    def get_status(self) -> Dict[str, Any]:
        return {
            "limits": dict(self._limits),
            "active": [
                {
                    "job_id": mt.job_id,
                    "task_class": mt.task_class,
                    "started_at": mt.started_at.isoformat(),
                    "timeout_secs": mt.timeout_secs,
                }
                for mt in self._active.values()
            ],
        }

    def acquire(
        self,
        task_class: str,
        job_id: str,
        timeout_secs: Optional[float] = None,
    ) -> "_ResourceContext":
        return _ResourceContext(self, task_class, job_id, timeout_secs)

    async def _register(self, task_class: str, job_id: str, timeout_secs: Optional[float]):
        task = asyncio.current_task()
        key = f"{job_id}:{task_class}"
        mt = ManagedTask(
            task_class=task_class,
            job_id=job_id,
            task=task,
            timeout_secs=timeout_secs,
        )
        async with self._lock:
            self._active[key] = mt

        if timeout_secs:
            asyncio.ensure_future(self._watchdog(key, timeout_secs))

    async def _deregister(self, task_class: str, job_id: str):
        key = f"{job_id}:{task_class}"
        async with self._lock:
            self._active.pop(key, None)

    async def _watchdog(self, key: str, timeout_secs: float):
        await asyncio.sleep(timeout_secs)
        async with self._lock:
            mt = self._active.get(key)
            if mt is not None and not mt.task.done():
                logger.warning(
                    "Watchdog: job %s task_class=%s exceeded %ss — cancelling",
                    mt.job_id, mt.task_class, timeout_secs,
                )
                mt.task.cancel()
                self._active.pop(key, None)

    async def release_all(self):
        """一鍵釋放：取消所有進行中任務，清空登記。"""
        async with self._lock:
            targets = list(self._active.values())
            self._active.clear()

        for mt in targets:
            if not mt.task.done():
                mt.task.cancel()
                logger.info("release_all: cancelled job %s", mt.job_id)

        logger.warning("ResourceGovernor: all tasks released (%d tasks)", len(targets))


class _ResourceContext:
    def __init__(
        self,
        governor: ResourceGovernor,
        task_class: str,
        job_id: str,
        timeout_secs: Optional[float],
    ):
        self._governor = governor
        self._task_class = task_class
        self._job_id = job_id
        self._timeout_secs = timeout_secs
        self._sem = governor._get_semaphore(task_class)

    async def __aenter__(self):
        logger.debug("Waiting for %s slot (job=%s)", self._task_class, self._job_id)
        await self._sem.acquire()
        logger.debug("Acquired %s slot (job=%s)", self._task_class, self._job_id)
        await self._governor._register(
            self._task_class, self._job_id, self._timeout_secs
        )
        return self

    async def __aexit__(self, exc_type, exc, tb):
        await self._governor._deregister(self._task_class, self._job_id)
        self._sem.release()
        logger.debug("Released %s slot (job=%s)", self._task_class, self._job_id)


# 全域單例
_governor: Optional[ResourceGovernor] = None


def get_governor() -> ResourceGovernor:
    global _governor
    if _governor is None:
        _governor = ResourceGovernor()
    return _governor
