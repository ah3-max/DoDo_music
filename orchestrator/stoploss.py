"""
迭代停損控制（S-007 骨架 / D-014）。

每個迴圈（selection / nurturing / qc）有最多次數 + 最多時間兩種停損。
任一達上限即停止並標需人工介入。

完整與 Dashboard 整合在 S-025；此處提供核心計數邏輯。
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.models.db import StoplossConfig

logger = logging.getLogger(__name__)

# G-16（P-A）：某 loop 在 stoploss_config 查無設定時，不再「無限制」（會白燒共用 GPU），
# 改 fail-closed 用保守預設上限，並對該 loop 警告一次。
_FALLBACK_LIMITS = {"max_iterations": 3, "max_minutes": 30}


class StoplossExceeded(Exception):
    """迴圈內停損達上限的統一例外（P1）。

    music/選圖/育成等 handler 內部迴圈達停損上限即 raise 此例外；狀態機
    `advance_job` 以 `except StoplossExceeded` 單一分支接住 → error + 通知
    （接手說明 §4.3：這是三個迴圈共用的唯一停損出口，B 軌迴圈也丟這個）。
    """

    def __init__(self, loop_type: str):
        self.loop_type = loop_type
        super().__init__(f"stoploss: {loop_type} 達上限")


@dataclass
class LoopState:
    loop_type: str
    iterations: int = 0
    started_at: Optional[datetime] = None

    def start(self):
        if self.started_at is None:
            self.started_at = datetime.now(timezone.utc)
        self.iterations += 1

    def elapsed_minutes(self) -> float:
        if self.started_at is None:
            return 0.0
        delta = datetime.now(timezone.utc) - self.started_at
        return delta.total_seconds() / 60.0


class StoplossManager:
    def __init__(self):
        self._states: Dict[str, LoopState] = {}
        self._warned_missing_cfg: set = set()

    @staticmethod
    def _key(job_id: str, loop_type: str, scope: Optional[str] = None) -> str:
        """狀態 key。無 scope＝gate 迴圈（2 段，`job:loop`）；有 scope＝stage 內子額度
        （3 段，`job:loop:scope`，如 `job:qc:intro`）。scope 讓 intro/outro/contrast
        各有獨立 qc 額度，不再共用一份（G-01）。"""
        return f"{job_id}:{loop_type}:{scope}" if scope else f"{job_id}:{loop_type}"

    def get_state(self, job_id: str, loop_type: str,
                  scope: Optional[str] = None) -> LoopState:
        key = self._key(job_id, loop_type, scope)
        if key not in self._states:
            self._states[key] = LoopState(loop_type=loop_type)
        return self._states[key]

    def reset(self, job_id: str, loop_type: str, scope: Optional[str] = None):
        self._states.pop(self._key(job_id, loop_type, scope), None)

    def reset_job(self, job_id: str):
        """清掉本 job 全部停損計數（記憶體，含 gate 與 scoped），供 error→queue 重試（G-02）。
        呼叫端另需把 `gate_state['_stoploss']` 一併移除，否則下次 hydrate 會還原舊計數。"""
        prefix = f"{job_id}:"
        for key in [k for k in self._states if k.startswith(prefix)]:
            self._states.pop(key, None)

    def reset_scoped(self, job_id: str):
        """清掉本 job 所有「帶 scope」的計數（3 段 key），保留 gate 退回計數（2 段 key）。

        於 `run_music_stage` 進入時呼叫：段內 qc 子額度與育成額度以「一次 stage 執行」
        為單位（Q4），每次重跑 stage 歸零；但 gate reject 累計（`job:qc` 等）不清，
        避免操作者反覆 reject 卻繞過停損（G-01/G-03）。
        """
        prefix = f"{job_id}:"
        for key in [k for k in self._states
                    if k.startswith(prefix) and k.count(":") >= 2]:
            self._states.pop(key, None)

    # ── 持久化（階段三 / §7.1）：計數存進 video_job.gate_state["_stoploss"]，容器重啟不歸零 ──
    def hydrate(self, job) -> None:
        """從 job.gate_state['_stoploss'] 還原計數到記憶體（重啟後首次推進時呼叫）。"""
        data = (getattr(job, "gate_state", None) or {}).get("_stoploss") or {}
        for loop_type, s in data.items():
            key = f"{job.id}:{loop_type}"
            if key not in self._states:
                st = LoopState(loop_type=loop_type, iterations=int(s.get("iterations", 0)))
                if s.get("started_at"):
                    try:
                        st.started_at = datetime.fromisoformat(s["started_at"])
                    except (ValueError, TypeError):
                        st.started_at = None
                self._states[key] = st

    def snapshot(self, job) -> None:
        """把本 job 目前計數寫回 job.gate_state['_stoploss']（重指派才被 ORM 標 dirty）。"""
        prefix = f"{job.id}:"
        out = {}
        for key, st in self._states.items():
            if key.startswith(prefix):
                out[key[len(prefix):]] = {
                    "iterations": st.iterations,
                    "started_at": st.started_at.isoformat() if st.started_at else None,
                }
        job.gate_state = {**(getattr(job, "gate_state", None) or {}), "_stoploss": out}

    async def check(
        self, job_id: str, loop_type: str, db: AsyncSession,
        scope: Optional[str] = None,
    ) -> bool:
        """
        呼叫前先呼叫 tick() 增加計數。
        回傳 True = 可繼續；False = 已超限，需停損。
        scope：stage 內子額度（如功能段 intro/outro/contrast、育成 nurture）；None＝gate 迴圈。
        """
        result = await db.execute(
            select(StoplossConfig).where(StoplossConfig.loop_type == loop_type)
        )
        cfg = result.scalar_one_or_none()
        if not cfg:
            # G-16：無 config 不再無限制，fail-closed 用保守預設並警告一次。
            if loop_type not in self._warned_missing_cfg:
                logger.warning(
                    "Stoploss: loop=%s 無 stoploss_config，fail-closed 用預設上限 %s",
                    loop_type, _FALLBACK_LIMITS,
                )
                self._warned_missing_cfg.add(loop_type)
            max_iterations = _FALLBACK_LIMITS["max_iterations"]
            max_minutes = _FALLBACK_LIMITS["max_minutes"]
        else:
            max_iterations = cfg.max_iterations
            max_minutes = cfg.max_minutes

        state = self.get_state(job_id, loop_type, scope)

        if state.iterations >= max_iterations:
            logger.warning(
                "Stoploss: job=%s loop=%s scope=%s reached max iterations %d",
                job_id, loop_type, scope, max_iterations,
            )
            return False

        if state.elapsed_minutes() >= max_minutes:
            logger.warning(
                "Stoploss: job=%s loop=%s scope=%s exceeded max time %d min",
                job_id, loop_type, scope, max_minutes,
            )
            return False

        return True

    def tick(self, job_id: str, loop_type: str, scope: Optional[str] = None):
        """每次迭代開始前呼叫，累計計數。scope 見 check()。"""
        state = self.get_state(job_id, loop_type, scope)
        state.start()
        logger.debug("Stoploss tick: job=%s loop=%s scope=%s iter=%d",
                     job_id, loop_type, scope, state.iterations)


_stoploss_manager: Optional[StoplossManager] = None


def get_stoploss_manager() -> StoplossManager:
    global _stoploss_manager
    if _stoploss_manager is None:
        _stoploss_manager = StoplossManager()
    return _stoploss_manager
