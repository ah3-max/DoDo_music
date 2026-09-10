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
import contextlib
from types import SimpleNamespace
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


@pytest.mark.asyncio
async def test_advance_job_skips_uploaded_job():
    """uploaded（終態，D-041）進 advance_job 應立即返回，不被 stage>6 打回 ready。
    stage=7 特意觸發 advance_job 內 `if job.stage > 6: job.status='ready'` 分支——
    若 uploaded 不在跳過集合（§4.6），此測試會紅。"""
    from orchestrator import statemachine as sm

    job = MagicMock()
    job.id = "J-0001"
    job.status = "uploaded"
    job.stage = 7

    result = MagicMock()
    result.scalar_one_or_none.return_value = job
    db = AsyncMock()
    db.execute = AsyncMock(return_value=result)

    await sm.advance_job("J-0001", db)

    assert job.status == "uploaded"   # 未被觸碰（未被打回 ready）
    db.commit.assert_not_called()


# ---------------------------------------------------------------------------
# decide_after_stage auto 三態（§5.2）— 純函式，向後相容（manual 不看 verdict）
# ---------------------------------------------------------------------------

def test_decide_auto_pass_advances():
    assert decide_after_stage(1, "auto", "pass") == ("advance", 2)


def test_decide_auto_pass_last_stage_ready():
    """最後一關（upload，stage 6）auto pass → ready（但實務 upload 鎖 manual）。"""
    assert decide_after_stage(6, "auto", "pass") == ("ready",)


def test_decide_auto_reject_returns_gate_key():
    assert decide_after_stage(2, "auto", "reject") == ("reject", "img")
    assert decide_after_stage(4, "auto", "reject") == ("reject", "music")


def test_decide_manual_ignores_verdict():
    """manual 一律 hold，不受 auto_verdict 影響（向後相容）。"""
    assert decide_after_stage(1, "manual", "pass") == ("hold",)
    assert decide_after_stage(1, "manual", "reject") == ("hold",)


def test_decide_off_advances_regardless_of_verdict():
    assert decide_after_stage(1, "off") == ("advance", 2)
    assert decide_after_stage(1, "off", "reject") == ("advance", 2)


# ---------------------------------------------------------------------------
# evaluate_auto_gate（§5.2 / §5.3）— 依現有欄位判定，拿不到依據 fail-closed reject
# ---------------------------------------------------------------------------

def _db_returning(*, scalar_one=None, first=None, raises=None):
    res = MagicMock()
    res.scalar_one_or_none.return_value = scalar_one
    res.scalars.return_value.first.return_value = first
    db = AsyncMock()
    if raises is not None:
        db.execute = AsyncMock(side_effect=raises)
    else:
        db.execute = AsyncMock(return_value=res)
    return db


@pytest.mark.asyncio
async def test_eval_dna_complete_passes():
    from orchestrator.gates import evaluate_auto_gate
    dna = SimpleNamespace(visual_style={"a": 1}, atmosphere_to_dynamics={"b": 1}, captions=["c"])
    job = MagicMock(id="J-0001")
    assert await evaluate_auto_gate("dna", job, _db_returning(scalar_one=dna)) == "pass"


@pytest.mark.asyncio
async def test_eval_dna_missing_visual_style_rejects():
    from orchestrator.gates import evaluate_auto_gate
    dna = SimpleNamespace(visual_style=None, atmosphere_to_dynamics={"b": 1}, captions=["c"])
    job = MagicMock(id="J-0001")
    assert await evaluate_auto_gate("dna", job, _db_returning(scalar_one=dna)) == "reject"


@pytest.mark.asyncio
async def test_eval_dna_no_script_rejects():
    from orchestrator.gates import evaluate_auto_gate
    job = MagicMock(id="J-0001")
    assert await evaluate_auto_gate("dna", job, _db_returning(scalar_one=None)) == "reject"


@pytest.mark.asyncio
async def test_eval_img_winner_passes():
    from orchestrator.gates import evaluate_auto_gate
    job = MagicMock(id="J-0001")
    winner = SimpleNamespace(id="a1", is_winner=True)
    assert await evaluate_auto_gate("img", job, _db_returning(first=winner)) == "pass"


@pytest.mark.asyncio
async def test_eval_img_no_winner_rejects():
    from orchestrator.gates import evaluate_auto_gate
    job = MagicMock(id="J-0001")
    assert await evaluate_auto_gate("img", job, _db_returning(first=None)) == "reject"


@pytest.mark.asyncio
async def test_eval_music_pass_within_threshold():
    from orchestrator.gates import evaluate_auto_gate
    from orchestrator.system_kv import DEFAULT_QC_THRESHOLDS
    dev_max = DEFAULT_QC_THRESHOLDS["deviation_max"]
    job = MagicMock(id="J-0001")
    qc = SimpleNamespace(passed=True, deviation_from_anchor=dev_max - 0.01, lufs=-14.0)
    assert await evaluate_auto_gate("music", job, _db_returning(first=qc)) == "pass"


@pytest.mark.asyncio
async def test_eval_music_over_threshold_rejects():
    from orchestrator.gates import evaluate_auto_gate
    from orchestrator.system_kv import DEFAULT_QC_THRESHOLDS
    dev_max = DEFAULT_QC_THRESHOLDS["deviation_max"]
    job = MagicMock(id="J-0001")
    qc = SimpleNamespace(passed=True, deviation_from_anchor=dev_max + 0.5, lufs=-14.0)
    assert await evaluate_auto_gate("music", job, _db_returning(first=qc)) == "reject"


@pytest.mark.asyncio
async def test_eval_music_none_metrics_failclosed(caplog):
    """QC 指標未產出（deviation/lufs=None，lufs 待 S-022）→ fail-closed reject + warning。"""
    from orchestrator.gates import evaluate_auto_gate
    job = MagicMock(id="J-0001")
    qc = SimpleNamespace(passed=True, deviation_from_anchor=None, lufs=None)
    with caplog.at_level("WARNING"):
        verdict = await evaluate_auto_gate("music", job, _db_returning(first=qc))
    assert verdict == "reject"
    assert any("fail-closed" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_eval_music_no_qc_rejects():
    from orchestrator.gates import evaluate_auto_gate
    job = MagicMock(id="J-0001")
    assert await evaluate_auto_gate("music", job, _db_returning(first=None)) == "reject"


@pytest.mark.asyncio
async def test_eval_gate_exception_failclosed():
    """§5.3：判定依據存取例外 → reject（不誤放）。"""
    from orchestrator.gates import evaluate_auto_gate
    job = MagicMock(id="J-0001")
    assert await evaluate_auto_gate("img", job, _db_returning(raises=RuntimeError("db down"))) == "reject"


@pytest.mark.asyncio
async def test_eval_upload_never_auto_passes():
    """upload 永不進 auto；保險起見 fail-closed。"""
    from orchestrator.gates import evaluate_auto_gate
    job = MagicMock(id="J-0001")
    assert await evaluate_auto_gate("upload", job, _db_returning()) == "reject"


# ---------------------------------------------------------------------------
# _handle_auto_reject（§5.2 / §5.3）— auto 退回受停損
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_handle_auto_reject_within_limit_requeues():
    from orchestrator import statemachine as sm
    job = MagicMock(id="J-0001", gate_state={}, status="render", stage=3)
    mgr = MagicMock()
    mgr.tick = MagicMock()
    mgr.check = AsyncMock(return_value=True)   # 未達上限
    db = AsyncMock()
    with patch("orchestrator.stoploss.get_stoploss_manager", lambda: mgr):
        await sm._handle_auto_reject(job, "img", 2, db)
    assert job.status == "queue"
    assert job.stage == 2                       # 退回 completed_stage
    assert job.gate_state["img"] == "rejected"
    mgr.tick.assert_called_once_with("J-0001", "selection")


@pytest.mark.asyncio
async def test_handle_auto_reject_at_limit_errors_and_does_not_rollback():
    from orchestrator import statemachine as sm
    job = MagicMock(id="J-0001", gate_state={}, status="render", stage=5)
    mgr = MagicMock()
    mgr.tick = MagicMock()
    mgr.check = AsyncMock(return_value=False)   # 達上限
    db = AsyncMock()
    with patch("orchestrator.stoploss.get_stoploss_manager", lambda: mgr):
        await sm._handle_auto_reject(job, "music", 4, db)
    assert job.status == "error"
    assert "需人工介入" in job.error_reason
    assert job.gate_state["music"] == "rejected"
    assert job.stage == 5                        # 不退回（停下）


@pytest.mark.asyncio
async def test_handle_auto_reject_dna_now_uses_stoploss():
    """階段三：dna 已加停損 loop → 會 tick，達上限（check=False）→ error（不再無限退回）。"""
    from orchestrator import statemachine as sm
    job = MagicMock(id="J-0001", gate_state={}, status="render", stage=2)
    mgr = MagicMock()
    mgr.tick = MagicMock()
    mgr.snapshot = MagicMock()
    mgr.check = AsyncMock(return_value=False)
    db = AsyncMock()
    with patch("orchestrator.stoploss.get_stoploss_manager", lambda: mgr):
        await sm._handle_auto_reject(job, "dna", 1, db)
    mgr.tick.assert_called_once_with("J-0001", "dna")
    assert job.status == "error"
    assert job.error_reason.startswith("stoploss: dna")


@pytest.mark.asyncio
async def test_auto_reject_stops_within_max_iterations():
    """§5.3 逆境：mock 永遠不合格，驗證在 max_iterations 內停下（不無限燒 GPU）。"""
    from orchestrator import statemachine as sm
    from orchestrator.stoploss import StoplossManager

    mgr = StoplossManager()
    cfg = SimpleNamespace(max_iterations=3, max_minutes=9999)
    res = MagicMock()
    res.scalar_one_or_none.return_value = cfg
    db = AsyncMock()
    db.execute = AsyncMock(return_value=res)
    job = MagicMock(id="J-LOOP", gate_state={})

    statuses = []
    with patch("orchestrator.stoploss.get_stoploss_manager", lambda: mgr):
        for _ in range(6):
            job.status = "queue"
            job.stage = 5
            await sm._handle_auto_reject(job, "img", 2, db)
            statuses.append(job.status)

    assert "error" in statuses                   # 一定會停下
    assert statuses.index("error") <= 3          # 在 max_iterations 內


# ---------------------------------------------------------------------------
# advance_job 整合（單一入口）— 取代原 check_gate 兩測；驗證 manual/auto 接線
# ---------------------------------------------------------------------------

class _FakeCtx:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *a):
        return False


class _FakeGov:
    def acquire(self, *a, **k):
        return _FakeCtx()


@contextlib.contextmanager
def _advance_env(gate_modes, *, handler_ok=True, auto_verdict=None):
    """patch advance_job 的外部相依：時段窗/governor/handler/gate modes/auto 判定/通知。"""
    from orchestrator import statemachine as sm
    handler = AsyncMock(return_value=handler_ok)
    notify = AsyncMock()
    with contextlib.ExitStack() as stack:
        stack.enter_context(patch.object(sm, "get_governor", lambda: _FakeGov()))
        stack.enter_context(patch.object(sm, "can_run", AsyncMock(return_value=True)))
        stack.enter_context(patch.dict(
            sm._HANDLERS, {0: handler, 1: handler, 2: handler, 4: handler}, clear=False))
        stack.enter_context(patch("orchestrator.gates.get_gate_modes",
                                  AsyncMock(return_value=gate_modes)))
        stack.enter_context(patch("orchestrator.gates.evaluate_auto_gate",
                                  AsyncMock(return_value=auto_verdict)))
        stack.enter_context(patch("orchestrator.notify.notify_event", notify))
        yield SimpleNamespace(handler=handler, notify=notify)


def _db_with_job(job):
    res = MagicMock()
    res.scalar_one_or_none.return_value = job
    db = AsyncMock()
    db.execute = AsyncMock(return_value=res)
    return db


@pytest.mark.asyncio
async def test_advance_job_manual_gate_holds_awaiting():
    """取代 test_check_gate_manual_sets_awaiting：manual 關推進後設 awaiting + 發 hold 通知。"""
    from orchestrator import statemachine as sm
    job = MagicMock(id="J-0001", stage=1, status="queue", gate_state={})
    db = _db_with_job(job)
    with _advance_env({"dna": "manual", "img": "off", "music": "off", "upload": "manual"}) as env:
        await sm.advance_job("J-0001", db)
    assert job.status == "awaiting"
    assert job.gate_state["dna"] == "pending"
    env.notify.assert_awaited_once()             # G4 hold 通知鉤子有被呼叫


@pytest.mark.asyncio
async def test_advance_job_off_gate_advances():
    """取代 test_check_gate_off_passes：off 關推進後回 queue 續跑，不設 awaiting。"""
    from orchestrator import statemachine as sm
    job = MagicMock(id="J-0001", stage=1, status="queue", gate_state={})
    db = _db_with_job(job)
    with _advance_env({"dna": "off", "img": "off", "music": "off", "upload": "manual"}) as env:
        await sm.advance_job("J-0001", db)
    assert job.status == "queue"
    assert job.stage == 2
    env.notify.assert_not_awaited()


@pytest.mark.asyncio
async def test_advance_job_auto_pass_advances():
    """auto 關判定 pass → 續跑下一階段（接線：evaluate_auto_gate → decide_after_stage）。"""
    from orchestrator import statemachine as sm
    job = MagicMock(id="J-0001", stage=2, status="queue", gate_state={})
    db = _db_with_job(job)
    with _advance_env({"dna": "off", "img": "auto", "music": "off", "upload": "manual"},
                      auto_verdict="pass"):
        await sm.advance_job("J-0001", db)
    assert job.status == "queue"
    assert job.stage == 3


@pytest.mark.asyncio
async def test_advance_job_auto_reject_invokes_handler():
    """auto 關判定 reject → 委派 _handle_auto_reject（帶 gate_key 與 completed_stage）。"""
    from orchestrator import statemachine as sm
    job = MagicMock(id="J-0001", stage=2, status="queue", gate_state={})
    db = _db_with_job(job)
    with _advance_env({"dna": "off", "img": "auto", "music": "off", "upload": "manual"},
                      auto_verdict="reject"):
        with patch.object(sm, "_handle_auto_reject", AsyncMock()) as h:
            await sm.advance_job("J-0001", db)
    h.assert_awaited_once()
    args = h.await_args.args
    assert args[1] == "img" and args[2] == 2     # gate_key, completed_stage


# ---------------------------------------------------------------------------
# S-028：advance_job error 分支發 "error" 通知（沿用 _advance_env 夾具）
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_advance_job_handler_false_emits_error():
    """handler 回傳 False → status=error 且發 error 通知（stage/reason 帶入）。"""
    from orchestrator import statemachine as sm
    job = MagicMock(id="J-1", stage=2, status="queue", gate_state={})
    db = _db_with_job(job)
    with _advance_env({"dna": "off", "img": "off", "music": "off", "upload": "manual"},
                      handler_ok=False) as env:
        await sm.advance_job("J-1", db)

    assert job.status == "error"
    env.notify.assert_awaited_once()
    args, kwargs = env.notify.await_args
    assert args[0] == "error"
    assert args[1] is job
    assert kwargs["stage"] == 2
    assert "returned False" in kwargs["reason"]


@pytest.mark.asyncio
async def test_advance_job_handler_exception_emits_error():
    """handler 拋例外 → status=error（含例外訊息）且發 error 通知。"""
    from orchestrator import statemachine as sm
    job = MagicMock(id="J-1", stage=2, status="queue", gate_state={})
    db = _db_with_job(job)
    boom = AsyncMock(side_effect=RuntimeError("kaboom"))
    with _advance_env({"dna": "off", "img": "off", "music": "off", "upload": "manual"}) as env:
        with patch.dict(sm._HANDLERS, {2: boom}, clear=False):
            await sm.advance_job("J-1", db)

    assert job.status == "error"
    assert "kaboom" in job.error_reason
    env.notify.assert_awaited_once()
    assert env.notify.await_args.args[0] == "error"


# ---------------------------------------------------------------------------
# G3 / 收尾回填 D2：_check_frame_similarity fail-closed
#   auto 判定關不誤放可見接縫；抽幀失敗一定有 warning log。
# ---------------------------------------------------------------------------

async def _fail_ffmpeg(*a, **k):
    return (1, "ffmpeg missing")


@pytest.mark.asyncio
async def test_frame_similarity_failclosed_in_production(monkeypatch, caplog):
    from orchestrator.services import video as V
    from orchestrator.config import settings

    monkeypatch.setattr(settings, "env", "production")
    monkeypatch.setattr(V, "run_ffmpeg", _fail_ffmpeg)
    with caplog.at_level("WARNING"):
        val = await V._check_frame_similarity("/no/such.mp4")
    assert val < V.SIMILARITY_THRESHOLD          # 不通過門檻 → 不放行
    assert any("fail-closed" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_frame_similarity_graceful_in_dev(monkeypatch, caplog):
    from orchestrator.services import video as V
    from orchestrator.config import settings

    monkeypatch.setattr(settings, "env", "dev")
    monkeypatch.setattr(V, "run_ffmpeg", _fail_ffmpeg)
    with caplog.at_level("WARNING"):
        val = await V._check_frame_similarity("/no/such.mp4")
    assert val == 1.0                            # dev graceful（不擋本機開發）
    assert any("graceful" in r.getMessage() for r in caplog.records)   # 仍有 warning
