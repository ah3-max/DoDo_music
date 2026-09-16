"""
七階段狀態機（S-010 / D-007 / D-008）。

階段：0 選材 → 1 DNA腳本 → 2 生圖選圖 → 3 圖生影片 → 4 音樂製作 → 5 文案 → 6 待上傳

Sprint 1：Stage 0~6 皆已接真實 handler（S-012~S-017）；Gate 完整邏輯仍待 S-024。
  - 每階段呼叫前以 can_run 檢查時段
  - 重型階段透過 ResourceGovernor 管理並發
  - 主迴圈 run_job_loop：持續輪詢 queue 狀態任務並推進

Gate 鉤子預留（完整邏輯在 S-024）：每階段完成後若該關開啟則置等待審批。
"""
import asyncio
import logging
from datetime import datetime, timezone
from typing import Callable, Dict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.models.db import VideoJob
from orchestrator.models.session import AsyncSessionLocal
from orchestrator.resources import get_governor
from orchestrator.scheduler import TaskClass, can_run
from orchestrator.stoploss import StoplossExceeded, get_stoploss_manager

logger = logging.getLogger(__name__)

STAGE_TASK_CLASS: Dict[int, TaskClass] = {
    0: TaskClass.cpu_light,      # 選材（趨勢分析）
    1: TaskClass.cpu_light,      # DNA 腳本
    2: TaskClass.gpu_heavy,      # 生圖選圖
    3: TaskClass.gpu_heavy,      # 圖生影片
    4: TaskClass.gpu_heavy,      # 音樂製作
    5: TaskClass.cpu_light,      # 文案
    6: TaskClass.cpu_light,      # 待上傳打包
}

# Gate 對應（哪個 stage 完成後觸發哪個 gate）
STAGE_GATE: Dict[int, str] = {
    1: "dna",
    2: "img",
    4: "music",
    6: "upload",
}


# ---------------------------------------------------------------------------
# Stub handler（仍為 stub 的階段共用）
# ---------------------------------------------------------------------------

async def _stub_handler(job: VideoJob, db: AsyncSession) -> bool:
    logger.info("[STUB] stage %d for job %s — will be replaced in later Sprint", job.stage, job.id)
    return True


# ---------------------------------------------------------------------------
# 真實 handler（Sprint 1 實作的部分）
# ---------------------------------------------------------------------------

async def _selection_handler(job: VideoJob, db: AsyncSession) -> bool:
    from orchestrator.services.selection import run_selection_stage
    return await run_selection_stage(job, db)


async def _dna_handler(job: VideoJob, db: AsyncSession) -> bool:
    from orchestrator.services.selection import run_dna_stage
    return await run_dna_stage(job, db)


async def _image_handler(job: VideoJob, db: AsyncSession) -> bool:
    from orchestrator.services.video import run_image_stage
    return await run_image_stage(job, db)


async def _video_handler(job: VideoJob, db: AsyncSession) -> bool:
    from orchestrator.services.video import run_video_stage
    return await run_video_stage(job, db)


async def _music_handler(job: VideoJob, db: AsyncSession) -> bool:
    from orchestrator.services.music import run_music_stage
    return await run_music_stage(job, db)


async def _copy_handler(job: VideoJob, db: AsyncSession) -> bool:
    from orchestrator.services.packaging import run_copy_stage
    return await run_copy_stage(job, db)


async def _package_handler(job: VideoJob, db: AsyncSession) -> bool:
    from orchestrator.services.packaging import run_package_stage
    return await run_package_stage(job, db)


# ---------------------------------------------------------------------------
# Handler 登錄表（換 sprint 只改這裡）
# ---------------------------------------------------------------------------

_HANDLERS: Dict[int, Callable] = {
    0: _selection_handler,   # S-012
    1: _dna_handler,         # S-012
    2: _image_handler,       # S-013
    3: _video_handler,       # S-014
    4: _music_handler,       # S-015/S-016
    5: _copy_handler,        # S-017
    6: _package_handler,     # S-017
}


# ---------------------------------------------------------------------------
# decide_after_stage：純函式，完成 stage 後應進哪個狀態（政策與 IO 分離）
# ---------------------------------------------------------------------------

def decide_after_stage(
    completed_stage: int, gate_mode: str, auto_verdict: str = None
) -> tuple:
    """
    純函式：完成 completed_stage 後，依 gate_mode（與 auto 判定）決定下一步。

    這是 gate 流程決策的**唯一**來源（off/manual/auto 三模式皆在此分流，D-040 單一語意）；
    auto 判定的 IO 在 gates.evaluate_auto_gate，套用 IO 在 advance_job。不做任何 DB/IO。

    參數：
      gate_mode    — "off" / "manual" / "auto"
      auto_verdict — 僅 auto 模式有意義："pass" / "reject"（其餘模式忽略，預設 None 保向後相容）

    回傳：
      ("hold",)            — gate manual → 等待人工審批
      ("reject", gate_key) — gate auto 判定不合格 → 退回該關對應 stage 重做（受停損，G2）
      ("ready",)           — 最後一階段完成且 gate 放行 → 標 ready
      ("advance", stage)   — 繼續跑下一階段
    """
    gate_key = STAGE_GATE.get(completed_stage)
    next_stage = completed_stage + 1

    if gate_key and gate_mode == "manual":
        return ("hold",)

    if gate_key and gate_mode == "auto" and auto_verdict == "reject":
        return ("reject", gate_key)

    if next_stage > 6:
        return ("ready",)

    return ("advance", next_stage)


# ---------------------------------------------------------------------------
# advance_job：推進單一任務一個階段
# ---------------------------------------------------------------------------

async def advance_job(job_id: str, db: AsyncSession) -> None:
    """
    嘗試將任務推進一個階段。

    流程：
      1. 讀 job；若不在可推進狀態則直接返回。
      2. can_run 時段檢查；不允許則置 queue 等待。
      3. ResourceGovernor 取得並發槽。
      4. 執行階段 handler；成功 → stage+1，失敗 → status=error。
      5. 階段完成後若對應 gate 開啟則置 pending（S-024 完整邏輯）。
    """
    result = await db.execute(select(VideoJob).where(VideoJob.id == job_id))
    job = result.scalar_one_or_none()
    if not job:
        logger.error("advance_job: job %s not found", job_id)
        return

    # 已在處理中或終止狀態，直接跳過（awaiting = gate 待審批；uploaded = 已上傳終態，D-041；皆不可觸碰）
    if job.status in ("render", "archived", "ready", "error", "paused", "awaiting", "uploaded"):
        return

    # 停損計數持久化（階段三 / §7.1）：重啟後從 gate_state 還原計數，避免歸零繞過上限
    get_stoploss_manager().hydrate(job)

    if job.stage > 6:
        job.status = "ready"
        await db.commit()
        return

    # 時段窗檢查
    now = datetime.now(timezone.utc)
    task_class = STAGE_TASK_CLASS.get(job.stage, TaskClass.cpu_light)
    if not await can_run(task_class, now, db):
        job.status = "queue"
        await db.commit()
        logger.info("Job %s stage %d queued — time window restriction", job_id, job.stage)
        return

    # 標記為執行中（防止 job loop 重複派送）
    job.status = "render"
    await db.commit()

    # ResourceGovernor 並發管理（gpu_heavy 受上限約束）
    governor = get_governor()
    timeout_secs = 7200.0 if task_class == TaskClass.gpu_heavy else 600.0

    try:
        async with governor.acquire(task_class.value, job_id, timeout_secs=timeout_secs):
            handler = _HANDLERS.get(job.stage, _stub_handler)
            try:
                success = await handler(job, db)
            except asyncio.CancelledError:
                # 看門狗超時取消
                job.status = "error"
                job.error_reason = f"stage {job.stage} cancelled by watchdog"
                await db.commit()
                logger.warning("Job %s stage %d cancelled by watchdog", job_id, job.stage)
                await _notify_safe("error", job, stage=job.stage, reason=job.error_reason)
                return
            except StoplossExceeded as e:
                # handler 內部迴圈達停損上限（P1）：三迴圈共用的唯一出口。
                # 停下、標需人工介入、發 stoploss_hit（不無限退回，D-014）。
                job.status = "error"
                job.error_reason = f"stoploss: {e.loop_type} 達上限，需人工介入"[:500]
                get_stoploss_manager().snapshot(job)   # 持久化計數（§7.1）
                await db.commit()
                logger.warning("Job %s stage %d 迴圈停損 (loop=%s) → error", job_id, job.stage, e.loop_type)
                await _notify_safe("stoploss_hit", job, loop=e.loop_type, stage=job.stage)
                return
            except Exception as exc:
                logger.exception("Stage %d handler raised for job %s", job.stage, job_id)
                job.status = "error"
                job.error_reason = str(exc)[:500]
                await db.commit()
                await _notify_safe("error", job, stage=job.stage, reason=job.error_reason)
                return

    except asyncio.CancelledError:
        # acquire 等待期間被取消（governor.release_all）
        job.status = "queue"
        await db.commit()
        return

    if not success:
        job.status = "error"
        job.error_reason = f"stage {job.stage} handler returned False"
        await db.commit()
        logger.warning("Job %s stage %d handler returned False", job_id, job.stage)
        await _notify_safe("error", job, stage=job.stage, reason=job.error_reason)
        return

    # 推進階段
    completed_stage = job.stage
    job.stage += 1

    # 讀 gate 模式 →（auto 時）判定 IO → 純函式決策 → 套用 IO
    # 單一判定入口：政策一律經 decide_after_stage，auto IO 一律經 gates.evaluate_auto_gate（D-040）。
    gate_key = STAGE_GATE.get(completed_stage)
    gate_mode = "off"
    auto_verdict = None
    if gate_key:
        from orchestrator.gates import evaluate_auto_gate, get_gate_modes
        modes = await get_gate_modes(db)
        gate_mode = modes.get(gate_key, "off")
        if gate_mode == "auto":
            auto_verdict = await evaluate_auto_gate(gate_key, job, db)

    decision = decide_after_stage(completed_stage, gate_mode, auto_verdict)

    if decision[0] == "hold":
        # JSONB 欄位必須重指派才被 ORM 標 dirty（in-place 修改不觸發）
        job.gate_state = {**(job.gate_state or {}), gate_key: "pending"}
        job.status = "awaiting"
        await db.commit()
        logger.info("AUDIT gate hold job=%s gate=%r → awaiting manual approval", job_id, gate_key)
        await _notify_safe("gate_pending", job, gate=gate_key)   # G4：hold 通知
        return

    if decision[0] == "reject":
        # auto 判定不合格 → 退回重做，受停損約束（G2 / D-014）
        await _handle_auto_reject(job, gate_key, completed_stage, db)
        return

    # 通過該關（off / auto-pass）→ 清該關停損計數，避免跨輪累積
    if gate_key:
        _reset_gate_stoploss(job_id, gate_key)
        get_stoploss_manager().snapshot(job)   # 持久化清除後的計數（§7.1）

    if decision[0] == "ready":
        job.status = "ready"
        await db.commit()
        logger.info("Job %s completed all stages → ready", job_id)
        return

    # decision[0] == "advance"
    job.status = "queue"
    await db.commit()
    logger.info("Job %s advanced to stage %d", job_id, job.stage)


# ---------------------------------------------------------------------------
# auto gate 退回 + 停損（G2 / D-014）與 hold 通知（G4）
# ---------------------------------------------------------------------------

def _reset_gate_stoploss(job_id: str, gate_key: str) -> None:
    """該關通過/審批後清掉對應停損計數（in-memory）。

    註（P-D 更新）：停損計數自階段三起已持久化到 `gate_state['_stoploss']`（容器重啟
    不歸零，見 stoploss.hydrate/snapshot）；此處只清該 gate loop 的 in-memory 計數，
    下次 snapshot 會把清除後的狀態寫回持久化層。error→queue 重試另由 patch_job 清整份
    `_stoploss`（G-02）。"""
    from orchestrator.gates import GATE_LOOP
    from orchestrator.stoploss import get_stoploss_manager
    loop_type = GATE_LOOP.get(gate_key)
    if loop_type:
        get_stoploss_manager().reset(job_id, loop_type)


async def _handle_auto_reject(job, gate_key: str, completed_stage: int, db: AsyncSession) -> None:
    """
    auto 判定 reject：tick+check 對應停損迴圈。
      - 達上限 → status=error、標「需人工介入」，**不退回**（停下，避免無限燒共用 GPU）。
      - 未達上限 → 退回產生此關的 stage（= completed_stage）重做、status=queue。
    （階段三：dna 已加 stoploss loop『dna』，不再是無上限退回；下方 else 僅為未知 gate 的保險。）
    """
    from orchestrator.gates import GATE_LOOP
    from orchestrator.stoploss import get_stoploss_manager

    loop_type = GATE_LOOP.get(gate_key)
    if loop_type is not None:
        mgr = get_stoploss_manager()
        mgr.tick(job.id, loop_type)
        mgr.snapshot(job)   # 持久化計數（§7.1）：合併進 gate_state 再與 gate 狀態一起 commit
        if not await mgr.check(job.id, loop_type, db):
            job.gate_state = {**(job.gate_state or {}), gate_key: "rejected"}
            job.status = "error"
            job.error_reason = f"stoploss: {loop_type} 達上限，需人工介入"[:500]
            await db.commit()
            logger.warning("Job %s gate %r auto-reject 達停損上限 (loop=%s) → error", job.id, gate_key, loop_type)
            await _notify_safe("stoploss_hit", job, loop=loop_type, gate=gate_key)
            return
    else:
        logger.warning("Job %s gate %r auto-reject 無對應停損迴圈，無上限退回（dna，見 TODO）", job.id, gate_key)

    job.gate_state = {**(job.gate_state or {}), gate_key: "rejected"}
    job.stage = completed_stage   # 退回產生此關的 stage 重做（= GATE_STAGE[gate_key]）
    job.status = "queue"
    await db.commit()
    logger.info("Job %s gate %r auto-reject → 退回 stage %d 重做", job.id, gate_key, completed_stage)


async def _notify_safe(event: str, job, **extra) -> None:
    """發一則通知事件，永不阻斷主流程（S-028）。

    notify_event 內部已對 n8n/Telegram 各自 swallow；此處再包一層，確保連
    import 失敗或組裝 payload 等任何例外都不會打斷狀態機（沿用 swallow，D-039）。
    事件統一入口：gate_pending / stoploss_hit / error / ready_for_upload 皆走此函式。
    """
    try:
        from orchestrator.notify import notify_event
        await notify_event(event, job, **extra)
    except Exception as e:
        logger.warning("notify %s 失敗 job=%s: %s", event, getattr(job, "id", "?"), e)


# ---------------------------------------------------------------------------
# run_job_loop：背景輪詢主迴圈（在 lifespan 以 asyncio.create_task 啟動）
# ---------------------------------------------------------------------------

# 追蹤目前正在處理中的 job id，避免同一任務被重複派送
_running: set[str] = set()
_POLL_INTERVAL = 5.0   # 秒


async def run_job_loop() -> None:
    """
    持續輪詢 status=queue 的任務並逐一派送 advance_job。

    - 每 _POLL_INTERVAL 秒掃一次
    - 已在處理中（_running）的任務跳過
    - 每個任務用獨立 asyncio.Task + DB Session 執行，互不阻塞
    """
    logger.info("Job loop started (poll=%.1fs)", _POLL_INTERVAL)
    while True:
        try:
            async with AsyncSessionLocal() as db:
                rows = (await db.execute(
                    select(VideoJob)
                    .where(VideoJob.status == "queue")
                    .order_by(VideoJob.priority.asc(), VideoJob.created_at.asc())
                    .limit(20)
                )).scalars().all()

            for job in rows:
                if job.id not in _running:
                    _running.add(job.id)
                    asyncio.create_task(
                        _advance_and_track(job.id),
                        name=f"advance-{job.id}",
                    )

        except Exception as e:
            logger.error("Job loop error: %s", e)

        await asyncio.sleep(_POLL_INTERVAL)


async def _advance_and_track(job_id: str) -> None:
    """包裝 advance_job，確保無論成敗都從 _running 移除。"""
    try:
        async with AsyncSessionLocal() as db:
            await advance_job(job_id, db)
    except Exception:
        logger.exception("Unhandled error advancing job %s", job_id)
    finally:
        _running.discard(job_id)
