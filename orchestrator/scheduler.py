"""
時段資源政策（S-006 / D-012 / D-015）+ APScheduler 排程服務（S-011）。

TaskClass（任務分級）：
  cpu_light       — CPU 輕量，任何時段皆可跑
  gpu_interactive — GPU 互動（操作者手動觸發），即使尖峰也允許
  gpu_heavy       — GPU 重型自動任務，尖峰要讓位

active_window(now, db)  → TimeWindow row（目前所在時段）
can_run(task_class, now, db) → bool

時段跨午夜（如 22:00–02:00）需正確處理。

SchedulerService（S-011）：
  APScheduler AsyncIOScheduler，每日依 ScheduleConfig 定時建新任務。
  防疊跑：若 queue 深度已達 max_queue_depth，跳過本次。
"""
import asyncio
import logging
from datetime import datetime, time, timezone
from enum import Enum
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.config import settings
from orchestrator.models.db import ScheduleConfig, StorageLibrary, TimeWindow, VideoJob

logger = logging.getLogger(__name__)

# 不佔佇列深度的狀態：終態與成片不算「待辦」（D-038 狀態語意；D-041 新增 uploaded 終態）
_QUEUE_DEPTH_EXCLUDE = ("ready", "uploaded", "archived")


class TaskClass(str, Enum):
    cpu_light = "cpu_light"
    gpu_interactive = "gpu_interactive"
    gpu_heavy = "gpu_heavy"


def _time_in_window(t: time, start: time, end: time) -> bool:
    """判斷時間 t 是否在 [start, end) 內，支援跨午夜。"""
    if start <= end:
        return start <= t < end
    # 跨午夜：e.g., 22:00 – 02:00
    return t >= start or t < end


async def active_window(
    now: datetime,
    db: AsyncSession,
) -> Optional[TimeWindow]:
    """回傳目前時刻所在的 TimeWindow row；找不到回 None。
    now 為 tz-aware UTC；換成操作者時區的牆鐘再比對（D-012）。
    """
    current_time = now.astimezone(ZoneInfo(settings.timezone)).time()
    result = await db.execute(select(TimeWindow))
    windows = result.scalars().all()

    for window in windows:
        if _time_in_window(current_time, window.start_time, window.end_time):
            return window
    return None


async def can_run(
    task_class: TaskClass,
    now: datetime,
    db: AsyncSession,
) -> bool:
    """
    判斷此時刻此任務類別是否允許執行。

    cpu_light → 永遠允許。
    gpu_interactive → 永遠允許（操作者手動觸發，預留算力，D-006）。
    gpu_heavy → 需查時段窗允許等級。
    """
    if task_class in (TaskClass.cpu_light, TaskClass.gpu_interactive):
        return True

    window = await active_window(now, db)
    if window is None:
        # 找不到時段窗：允許（避免全卡死）
        logger.warning("No time window found for %s; allowing by default", now)
        return True

    allowed: list = window.allowed_levels or []
    result = task_class.value in allowed
    if not result:
        logger.info(
            "Task class %s not allowed in window %r (allowed: %s)",
            task_class, window.name, allowed,
        )
    return result


# ---------------------------------------------------------------------------
# S-011：APScheduler 每日排程服務
# ---------------------------------------------------------------------------

class SchedulerService:
    """
    每日依 ScheduleConfig 定時建新任務（FR-011）。

    防疊跑：目前 queue 深度 ≥ max_queue_depth 時略過。
    設定變更後呼叫 reload() 動態更新觸發時間。
    """

    def __init__(self) -> None:
        self._apscheduler: Optional[object] = None  # AsyncIOScheduler，延遲 import
        self._started = False

    async def start(self) -> None:
        """在 FastAPI lifespan 啟動時呼叫。"""
        from apscheduler.schedulers.asyncio import AsyncIOScheduler  # type: ignore
        self._apscheduler = AsyncIOScheduler()
        await self._apply_config()
        self._apscheduler.start()
        self._started = True
        logger.info("SchedulerService started")

    async def stop(self) -> None:
        if self._started and self._apscheduler:
            self._apscheduler.shutdown(wait=False)
            self._started = False
            logger.info("SchedulerService stopped")

    async def reload(self) -> None:
        """設定頁儲存後呼叫；動態更新觸發時間。"""
        if self._started:
            await self._apply_config()

    # ------------------------------------------------------------------

    async def _apply_config(self) -> None:
        """讀 DB ScheduleConfig，更新 APScheduler job。"""
        from apscheduler.triggers.cron import CronTrigger  # type: ignore
        from orchestrator.models.session import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            cfg = (await db.execute(
                select(ScheduleConfig).where(ScheduleConfig.id == "default")
            )).scalar_one_or_none()

        sched = self._apscheduler

        # 每日保留清理（S-019 / D-034）：獨立於「每日建任務」排程，
        # 即使建任務排程關閉也照常清理（其開關由 RetentionConfig.enabled 控制）。
        self._apply_retention_sweep(sched)

        # 硬體低頻取樣（S-026 Unit C / D-026）：獨立 interval job，常駐取樣供 K 線。
        self._apply_hardware_sampler(sched)

        # 先移除舊 job（若有）
        if sched.get_job("daily_create_job"):
            sched.remove_job("daily_create_job")

        if not cfg or not cfg.enabled:
            logger.info("SchedulerService: daily schedule disabled")
            return

        t = cfg.daily_time
        trigger = CronTrigger(hour=t.hour, minute=t.minute, timezone=settings.timezone)
        sched.add_job(
            self._create_daily_job,
            trigger=trigger,
            id="daily_create_job",
            replace_existing=True,
            misfire_grace_time=300,
        )
        logger.info(
            "SchedulerService: daily trigger set at %s %02d:%02d",
            settings.timezone, t.hour, t.minute,
        )

    async def _create_daily_job(self) -> None:
        """每日觸發：若 queue 深度未滿，建立新任務並推入 queue。"""
        from orchestrator.models.id_gen import next_job_id
        from orchestrator.models.session import AsyncSessionLocal
        from orchestrator.storage_manager import StorageManager

        async with AsyncSessionLocal() as db:
            # 讀 config（可能已更新）
            cfg = (await db.execute(
                select(ScheduleConfig).where(ScheduleConfig.id == "default")
            )).scalar_one_or_none()
            if not cfg or not cfg.enabled:
                return

            # 計算目前 queue 深度（不含 ready / uploaded / archived）
            depth = (await db.execute(
                select(func.count()).select_from(VideoJob).where(
                    VideoJob.status.not_in(_QUEUE_DEPTH_EXCLUDE)
                )
            )).scalar() or 0

            if depth >= cfg.max_queue_depth:
                logger.info(
                    "SchedulerService: queue depth %d >= max %d, skipping",
                    depth, cfg.max_queue_depth,
                )
                return

            # 解析儲存庫
            mgr = StorageManager(db)
            try:
                library = await mgr.resolve_library_for_new_job()
            except Exception as e:
                logger.error("SchedulerService: no available library: %s", e)
                return

            now_str = datetime.now(ZoneInfo(settings.timezone)).strftime("%Y-%m-%d")
            job_id = await next_job_id(db)
            project_dir = await mgr.make_project_dir(library, now_str, "bgm", job_id)

            from orchestrator.services.length import length_suggestion
            length_min = (await length_suggestion(db))["suggested_min"]
            job = VideoJob(
                id=job_id,
                title=f"自動排程 {now_str}",
                length_target_min=length_min,
                stage=0,
                status="queue",
                priority=0,
                library_id=library.id,
                project_dir=project_dir,
                gate_state={},
            )
            db.add(job)
            await db.commit()
            logger.info("SchedulerService: created job %s → %s", job_id, project_dir)

    # ------------------------------------------------------------------
    # S-019：每日保留清理排程
    # ------------------------------------------------------------------

    def _apply_retention_sweep(self, sched) -> None:
        """註冊/更新每日保留清理 job（CronTrigger，本地時區）。"""
        from apscheduler.triggers.cron import CronTrigger  # type: ignore
        from orchestrator.services.retention import (
            RETENTION_SWEEP_HOUR, RETENTION_SWEEP_MINUTE,
        )

        if sched.get_job("daily_retention_sweep"):
            sched.remove_job("daily_retention_sweep")

        trigger = CronTrigger(
            hour=RETENTION_SWEEP_HOUR,
            minute=RETENTION_SWEEP_MINUTE,
            timezone=settings.timezone,
        )
        sched.add_job(
            self._run_retention_sweep,
            trigger=trigger,
            id="daily_retention_sweep",
            replace_existing=True,
            misfire_grace_time=3600,
        )
        logger.info(
            "SchedulerService: retention sweep set at %s %02d:%02d",
            settings.timezone, RETENTION_SWEEP_HOUR, RETENTION_SWEEP_MINUTE,
        )

    async def _run_retention_sweep(self) -> None:
        """每日觸發：開 session 跑保留清理掃描。"""
        from orchestrator.models.session import AsyncSessionLocal
        from orchestrator.services.retention import run_retention_sweep

        async with AsyncSessionLocal() as db:
            await run_retention_sweep(db)

    # ------------------------------------------------------------------
    # S-026 Unit C：硬體低頻取樣排程
    # ------------------------------------------------------------------

    def _apply_hardware_sampler(self, sched) -> None:
        """註冊/更新硬體低頻取樣 job（IntervalTrigger，常駐）。"""
        from apscheduler.triggers.interval import IntervalTrigger  # type: ignore
        from orchestrator.api.hardware import HW_SAMPLE_INTERVAL_SECS

        if sched.get_job("hardware_sampler"):
            sched.remove_job("hardware_sampler")
        sched.add_job(
            self._run_hardware_sample,
            trigger=IntervalTrigger(seconds=HW_SAMPLE_INTERVAL_SECS),
            id="hardware_sampler",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        logger.info(
            "SchedulerService: hardware sampler every %ds", HW_SAMPLE_INTERVAL_SECS
        )

    async def _run_hardware_sample(self) -> None:
        """低頻觸發：取樣硬體讀數寫入 hardware_sample，並裁剪過舊樣本。"""
        from orchestrator.models.session import AsyncSessionLocal
        from orchestrator.api.hardware import sample_and_store

        async with AsyncSessionLocal() as db:
            await sample_and_store(db)


_scheduler_service: Optional[SchedulerService] = None


def get_scheduler_service() -> SchedulerService:
    global _scheduler_service
    if _scheduler_service is None:
        _scheduler_service = SchedulerService()
    return _scheduler_service
