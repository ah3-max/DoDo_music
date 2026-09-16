"""P-A（2026-09-15）：停損 scope 子額度、reset_scoped/reset_job、G-16 fail-closed。

（patch_job error→queue 清計數的端點測試在 test_patch_retry.py。）
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from orchestrator.stoploss import StoplossManager, _FALLBACK_LIMITS


class _Result:
    def __init__(self, val):
        self._val = val

    def scalar_one_or_none(self):
        return self._val


def _db(cfg):
    db = AsyncMock()
    db.execute = AsyncMock(return_value=_Result(cfg))
    return db


_CFG3 = SimpleNamespace(loop_type="qc", max_iterations=3, max_minutes=30)


# ── G-01：功能段各有獨立 qc 額度（scope），不共用 ──────────────────────────

def test_scoped_counts_are_independent():
    m = StoplossManager()
    m.tick("J-1", "qc", scope="intro")
    m.tick("J-1", "qc", scope="intro")
    m.tick("J-1", "qc", scope="outro")
    assert m.get_state("J-1", "qc", "intro").iterations == 2
    assert m.get_state("J-1", "qc", "outro").iterations == 1
    assert m.get_state("J-1", "qc").iterations == 0        # gate 計數（無 scope）獨立


@pytest.mark.asyncio
async def test_one_segment_stops_at_limit_others_unaffected():
    m = StoplossManager()
    # intro 連續失敗到上限 3：第 3 次 tick 後 check False
    for _ in range(3):
        m.tick("J-1", "qc", scope="intro")
    assert await m.check("J-1", "qc", _db(_CFG3), scope="intro") is False
    # outro 只失敗 2 次 → 仍可繼續
    m.tick("J-1", "qc", scope="outro")
    m.tick("J-1", "qc", scope="outro")
    assert await m.check("J-1", "qc", _db(_CFG3), scope="outro") is True


# ── G-01/G-03：reset_scoped 清 scoped、保留 gate 計數 ─────────────────────

def test_reset_scoped_keeps_gate_count():
    m = StoplossManager()
    m.tick("J-1", "qc")                       # gate reject 累計（2 段 key）
    m.tick("J-1", "qc")
    m.tick("J-1", "qc", scope="intro")        # 段內子額度（3 段 key）
    m.tick("J-1", "nurturing", scope="nurture")
    m.reset_scoped("J-1")
    assert m.get_state("J-1", "qc").iterations == 2                 # gate 保留
    assert m.get_state("J-1", "qc", "intro").iterations == 0        # scoped 清掉
    assert m.get_state("J-1", "nurturing", "nurture").iterations == 0


def test_reset_job_clears_everything():
    m = StoplossManager()
    m.tick("J-1", "qc")
    m.tick("J-1", "qc", scope="intro")
    m.tick("J-2", "qc")                       # 別的 job 不受影響
    m.reset_job("J-1")
    assert m.get_state("J-1", "qc").iterations == 0
    assert m.get_state("J-1", "qc", "intro").iterations == 0
    assert m.get_state("J-2", "qc").iterations == 1


# ── G-16：無 config → fail-closed（非無限制），警告一次 ────────────────────

@pytest.mark.asyncio
async def test_no_config_fail_closed():
    m = StoplossManager()
    n = _FALLBACK_LIMITS["max_iterations"]
    for _ in range(n):
        m.tick("J-1", "weird")
    # 第 n 次後達預設上限 → False（不是無限制的 True）
    assert await m.check("J-1", "weird", _db(None)) is False


@pytest.mark.asyncio
async def test_no_config_warns_once():
    m = StoplossManager()
    m.tick("J-1", "weird")
    await m.check("J-1", "weird", _db(None))
    await m.check("J-1", "weird", _db(None))
    assert m._warned_missing_cfg == {"weird"}     # 只記一次


@pytest.mark.asyncio
async def test_with_config_under_limit_ok():
    m = StoplossManager()
    m.tick("J-1", "qc", scope="intro")
    assert await m.check("J-1", "qc", _db(_CFG3), scope="intro") is True


# ── 持久化：scope key round-trip ─────────────────────────────────────────

def test_scope_key_persists_roundtrip():
    m1 = StoplossManager()
    m1.tick("J-1", "qc", scope="intro")
    m1.tick("J-1", "qc", scope="intro")
    m1.tick("J-1", "nurturing", scope="nurture")
    job = SimpleNamespace(id="J-1", gate_state={})
    m1.snapshot(job)
    assert "qc:intro" in job.gate_state["_stoploss"]
    assert job.gate_state["_stoploss"]["qc:intro"]["iterations"] == 2

    m2 = StoplossManager()
    m2.hydrate(job)
    assert m2.get_state("J-1", "qc", "intro").iterations == 2
    assert m2.get_state("J-1", "nurturing", "nurture").iterations == 1
