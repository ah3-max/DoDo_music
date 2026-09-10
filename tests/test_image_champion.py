"""P2：冠軍挑戰選圖迴圈 — 評審/重生/成對比較/停損（純 fake，不需 PG）。"""
from types import SimpleNamespace

import pytest

from orchestrator.services import video as V
from orchestrator.stoploss import StoplossExceeded
from tests.support_s13_16 import FakeComfy


class _FakeDB:
    def add(self, obj): pass
    async def flush(self): pass
    async def commit(self): pass


class _FakeStoploss:
    def __init__(self, max_iter=99):
        self.max_iter = max_iter
        self.ticks = 0
    def tick(self, job_id, loop_type): self.ticks += 1
    async def check(self, job_id, loop_type, db): return self.ticks < self.max_iter


_DNA = SimpleNamespace(visual_style={"setting": "cabin", "palette": ["blue"]})
_ROUTE = {"endpoint": "http://x", "workflow_json": {
    "1": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
    "2": {"class_type": "KSampler", "inputs": {"seed": 0}},
}}


def _install(monkeypatch, review_fn, rewrite_fn=None, pairwise_fn=None,
             stoploss=None, comfy=None):
    async def _dna(job, db): return _DNA
    async def _route(t, db): return _ROUTE
    async def _th(db): return {"img_pass_score": 6.0}
    monkeypatch.setattr(V, "_get_dna", _dna)
    monkeypatch.setattr(V, "resolve_route", _route)
    monkeypatch.setattr(V, "get_qc_thresholds", _th)
    monkeypatch.setattr(V, "get_comfy_client", lambda: comfy or FakeComfy())
    monkeypatch.setattr(V, "get_stoploss_manager", lambda: stoploss or _FakeStoploss())
    monkeypatch.setattr(V, "_llm_review_batch", review_fn)
    if rewrite_fn:
        monkeypatch.setattr(V, "_rewrite_prompt", rewrite_fn)
    if pairwise_fn:
        monkeypatch.setattr(V, "_llm_pairwise_better", pairwise_fn)


def _job(tmp_path):
    return SimpleNamespace(id="J-0001", project_dir=str(tmp_path))


@pytest.mark.asyncio
async def test_batch_fail_triggers_rewrite_then_succeeds(tmp_path, monkeypatch):
    seen_positives = []
    calls = {"n": 0}

    async def review(dna, paths, db, img_pass_score):
        calls["n"] += 1
        ok = calls["n"] >= 2
        return {"scores": [8.0 if ok else 3.0] * len(paths),
                "winner_index": 0 if ok else -1,
                "batch_ok": ok, "feedback": "太暗"}

    async def rewrite(dna, feedback, positive, negative, db):
        seen_positives.append(positive)
        return positive + " brighter", negative

    _install(monkeypatch, review, rewrite_fn=rewrite)
    assert await V.run_image_stage(_job(tmp_path), _FakeDB()) is True
    assert calls["n"] == 2                 # 第一輪不達標→改寫→第二輪達標
    assert len(seen_positives) == 1        # 提示詞工程師被呼叫一次


@pytest.mark.asyncio
async def test_pairwise_keeps_old_winner(tmp_path, monkeypatch):
    calls = {"n": 0}

    async def review(dna, paths, db, img_pass_score):
        calls["n"] += 1
        # 第一輪不達標（設暫定 best），第二輪達標
        ok = calls["n"] >= 2
        return {"scores": [7.0] * len(paths), "winner_index": 0 if ok else -1,
                "batch_ok": ok, "feedback": "x"}

    async def rewrite(dna, feedback, positive, negative, db):
        return positive + " v2", negative

    async def pairwise(new, old, db):
        return False   # 舊冠軍較佳

    _install(monkeypatch, review, rewrite_fn=rewrite, pairwise_fn=pairwise)

    captured = {}
    db = _FakeDB()
    orig_add = db.add
    winners = []
    # 攔 commit 前的 best：改寫 db.add 收集 assets，最後看誰 is_winner
    added = []
    db.add = lambda a: added.append(a)
    assert await V.run_image_stage(_job(tmp_path), db) is True
    win = [a for a in added if a.is_winner]
    assert len(win) == 1
    assert win[0].meta["round"] == 0       # 成對比較留舊 → 冠軍是第一輪那張


@pytest.mark.asyncio
async def test_always_fail_hits_selection_stoploss(tmp_path, monkeypatch):
    async def review(dna, paths, db, img_pass_score):
        return {"scores": [1.0] * len(paths), "winner_index": -1,
                "batch_ok": False, "feedback": "爛"}

    async def rewrite(dna, feedback, positive, negative, db):
        return positive + " x", negative

    sl = _FakeStoploss(max_iter=3)
    _install(monkeypatch, review, rewrite_fn=rewrite, stoploss=sl)
    with pytest.raises(StoplossExceeded) as ei:
        await V.run_image_stage(_job(tmp_path), _FakeDB())
    assert ei.value.loop_type == "selection"
    assert sl.ticks == 3
