"""
F2 Gate 三缺陷修補驗收測試。

decide_after_stage 從 statemachine 匯入（真邏輯，非測試副本）：
- manual gate → 停 awaiting
- approve → 回 queue
- reject → 退回對應 stage
- upload gate (stage 6) → 不自動 ready

advance_job 行為：
- status=awaiting 的 job 不被觸碰
"""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from orchestrator.statemachine import STAGE_GATE, decide_after_stage
from orchestrator.api.jobs import GATE_STAGE


# ---------------------------------------------------------------------------
# 測試：decide_after_stage 純函式語意（守 statemachine 中的真邏輯）
# ---------------------------------------------------------------------------

def test_dna_gate_manual_holds():
    result = decide_after_stage(completed_stage=1, gate_mode="manual")
    assert result == ("hold",)


def test_dna_gate_off_advances():
    result = decide_after_stage(completed_stage=1, gate_mode="off")
    assert result[0] == "advance"
    assert result[1] == 2


def test_upload_gate_manual_holds_not_ready():
    """upload gate（stage 6）manual → hold，不可直接 ready。"""
    result = decide_after_stage(completed_stage=6, gate_mode="manual")
    assert result == ("hold",)


def test_upload_gate_off_gives_ready():
    """upload gate off → stage 7 > 6 → ready。"""
    result = decide_after_stage(completed_stage=6, gate_mode="off")
    assert result == ("ready",)


def test_normal_stage_no_gate_advances():
    result = decide_after_stage(completed_stage=0, gate_mode="off")
    assert result == ("advance", 1)


# ---------------------------------------------------------------------------
# 測試：GATE_STAGE 對應表正確
# ---------------------------------------------------------------------------

def test_gate_stage_mapping():
    assert GATE_STAGE["dna"] == 1
    assert GATE_STAGE["img"] == 2
    assert GATE_STAGE["music"] == 4
    assert GATE_STAGE["upload"] == 6


# ---------------------------------------------------------------------------
# 測試：gate_reject 真呼叫 — 斷言 job.stage 退回且 status=queue
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_gate_reject_rolls_back_stage_and_requeues():
    """gate_reject 後 job.stage 退回 GATE_STAGE[gate]，status 回 queue（非 render）。
    刪掉 jobs.py 那行 job.stage = GATE_STAGE[gate] 本測試會紅。
    """
    from orchestrator.api.jobs import gate_reject, GateAction

    job = MagicMock()
    job.id = "J-0001"
    job.stage = 2          # 已推進到 stage 2
    job.status = "awaiting"
    job.gate_state = {"dna": "pending"}

    result = MagicMock()
    result.scalar_one_or_none.return_value = job
    db = AsyncMock()
    db.execute = AsyncMock(return_value=result)

    await gate_reject("J-0001", "dna", GateAction(), db)

    assert job.stage == GATE_STAGE["dna"]   # 退回 stage 1
    assert job.status == "queue"            # 交回迴圈，非 render
    assert job.gate_state["dna"] == "rejected"
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_gate_approve_requeues():
    """gate_approve 後 status=queue（讓迴圈接手），非 render。"""
    from orchestrator.api.jobs import gate_approve, GateAction

    job = MagicMock()
    job.id = "J-0001"
    job.status = "awaiting"
    job.gate_state = {"dna": "pending"}

    result = MagicMock()
    result.scalar_one_or_none.return_value = job
    db = AsyncMock()
    db.execute = AsyncMock(return_value=result)

    await gate_approve("J-0001", "dna", GateAction(), db)

    assert job.status == "queue"
    assert job.gate_state["dna"] == "approved"
    db.commit.assert_awaited_once()


# ---------------------------------------------------------------------------
# 測試：advance_job 跳過 awaiting job（hold 不被撈回續跑）
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_advance_job_skips_awaiting_job():
    """awaiting job 進入 advance_job 應立即返回，status/stage 不變。
    此條 + test_check_gate_manual_sets_awaiting 合起來守「設 awaiting → 不再處理」。
    """
    from orchestrator import statemachine as sm

    job = MagicMock()
    job.id = "J-0001"
    job.status = "awaiting"
    job.stage = 2

    result = MagicMock()
    result.scalar_one_or_none.return_value = job
    db = AsyncMock()
    db.execute = AsyncMock(return_value=result)

    await sm.advance_job("J-0001", db)

    assert job.status == "awaiting"   # 未被觸碰
    db.commit.assert_not_called()


# ---------------------------------------------------------------------------
# 測試：check_gate 傳 job ORM 物件並設 awaiting
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_check_gate_manual_sets_awaiting():
    from orchestrator.gates import check_gate

    job = MagicMock()
    job.id = "J-0001"
    job.gate_state = {}

    db = AsyncMock()

    async def mock_get_gate_modes(db):
        return {"dna": "manual", "img": "off", "music": "off", "upload": "manual"}

    with patch("orchestrator.gates.get_gate_modes", side_effect=mock_get_gate_modes):
        result = await check_gate("dna", job, db)

    assert result == "pending"
    assert job.status == "awaiting"
    assert job.gate_state.get("dna") == "pending"
    db.commit.assert_called_once()


@pytest.mark.asyncio
async def test_check_gate_off_passes():
    from orchestrator.gates import check_gate

    job = MagicMock()
    job.id = "J-0001"
    db = AsyncMock()

    async def mock_get_gate_modes(db):
        return {"dna": "off", "img": "off", "music": "off", "upload": "manual"}

    with patch("orchestrator.gates.get_gate_modes", side_effect=mock_get_gate_modes):
        result = await check_gate("dna", job, db)

    assert result == "pass"
    db.commit.assert_not_called()
