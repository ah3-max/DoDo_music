"""P3：育成選錨點 — family_consistency 純函式 + 育成迴圈（fakes，不需 PG）。"""
from types import SimpleNamespace

import pytest

from orchestrator.services import music as M
from orchestrator.stoploss import StoplossExceeded


# ── family_consistency / _key_consistency 純函式 ──────────────────────────────

def _qc(key="C", dev=0.0):
    return SimpleNamespace(key=key, deviation_from_anchor=dev, bpm=100.0, loop_score=0.9)


def test_key_consistency_same_fifth_other():
    assert M._key_consistency("C", "C") == 1.0
    assert M._key_consistency("C", "G") == 0.5     # 完全五度
    assert M._key_consistency("C", "F") == 0.5     # 完全四度
    assert M._key_consistency("C", "C#") == 0.0
    assert M._key_consistency("C", None) == 0.0


def test_family_consistency_prefers_low_deviation():
    parent = _qc("C")
    fam_a = [_qc("C", 0.4), _qc("C", 0.4)]     # 同 key 但偏離大
    fam_b = [_qc("C", 0.02), _qc("C", 0.02)]   # 偏離小
    assert M.family_consistency(parent, fam_b) > M.family_consistency(parent, fam_a)


def test_family_consistency_failed_members_lower():
    parent = _qc("C")
    good = [_qc("C", 0.02), _qc("C", 0.02)]
    half = [_qc("C", 0.02), None]
    assert M.family_consistency(parent, half) < M.family_consistency(parent, good)
    assert M.family_consistency(parent, [None, None]) == 0.0


# ── 育成迴圈 ──────────────────────────────────────────────────────────────────

class _FakeDB:
    def __init__(self): self.added = []
    def add(self, o): self.added.append(o)
    async def flush(self): pass
    async def commit(self): pass


class _FakeComfy:
    def __init__(self, fail=False): self.fail = fail; self.n = 0
    async def submit_and_fetch(self, e, w, o, d):
        self.n += 1
        if self.fail:
            raise RuntimeError("gen fail")
        return [f"/tmp/fam_{self.n}.wav"]


class _FakeStoploss:
    def __init__(self, max_iter=99): self.max_iter = max_iter; self.ticks = 0
    def tick(self, j, l, scope=None): self.ticks += 1
    async def check(self, j, l, db, scope=None): return self.ticks < self.max_iter


_ROUTE = {"endpoint": "http://x", "workflow_json": {}}
_DNA = {"key": "C major", "tempo_bpm": 100, "mood": "calm"}
_JOB = SimpleNamespace(id="J-0001", project_dir="/tmp")


def _cand(aid, bpm, loop=0.9, passed=True):
    asset = SimpleNamespace(id=aid, meta={}, path=f"/tmp/{aid}.wav",
                            is_winner=False, status="candidate")
    qc = SimpleNamespace(key="C", bpm=bpm, loop_score=loop, passed=passed,
                         deviation_from_anchor=0.0)
    return (asset, qc)


@pytest.mark.asyncio
async def test_nurture_picks_best_family_consistency(monkeypatch):
    # A(bpm120) 家族偏離大、B(bpm90) 家族偏離小 → 選 B
    async def _member_qc(path, anchor_bpm=None, thresholds=None):
        dev = 0.4 if anchor_bpm == 120 else 0.02
        return {"key": "C", "bpm": anchor_bpm, "lufs": -14.0, "clipping": False,
                "silence": False, "loop_score": 0.9,
                "deviation_from_anchor": dev, "passed": True}
    monkeypatch.setattr(M, "run_audio_qc", _member_qc)

    cands = [_cand("A", 120), _cand("B", 90)]
    th = {"nurture_candidates": 2, "loop_score_min": 0.70}
    db = _FakeDB()
    anchor, aqc = await M._select_anchor_by_nurture(
        cands, _DNA, _ROUTE, _FakeComfy(), "/tmp", th, _JOB, db, _FakeStoploss())
    assert anchor.id == "B"
    # 家族成員數 = 入圍(2) × 2
    fam = [a for a in db.added if getattr(a, "type", None) == "music"
           and getattr(a, "meta", {}).get("role") in ("variation", "extension")]
    assert len(fam) == 4


@pytest.mark.asyncio
async def test_nurture_fallback_when_loop_low(monkeypatch):
    async def _member_qc(path, anchor_bpm=None, thresholds=None):
        return {"key": "C", "bpm": anchor_bpm, "lufs": -14.0, "clipping": False,
                "silence": False, "loop_score": 0.9,
                "deviation_from_anchor": 0.02, "passed": True}
    monkeypatch.setattr(M, "run_audio_qc", _member_qc)

    cands = [_cand("A", 100, loop=0.4), _cand("B", 90, loop=0.3)]
    th = {"nurture_candidates": 2, "loop_score_min": 0.70}
    anchor, aqc = await M._select_anchor_by_nurture(
        cands, _DNA, _ROUTE, _FakeComfy(), "/tmp", th, _JOB, _FakeDB(), _FakeStoploss())
    assert anchor.id == "A"                       # loop 高者排前 → 第一個 passed
    assert anchor.meta.get("anchor_fallback") is True


@pytest.mark.asyncio
async def test_nurture_stoploss(monkeypatch):
    async def _member_qc(path, anchor_bpm=None, thresholds=None):
        return {"key": "C", "bpm": anchor_bpm, "lufs": -14.0, "clipping": False,
                "silence": False, "loop_score": 0.9,
                "deviation_from_anchor": 0.02, "passed": True}
    monkeypatch.setattr(M, "run_audio_qc", _member_qc)

    cands = [_cand("A", 100), _cand("B", 90), _cand("C", 80)]
    th = {"nurture_candidates": 3, "loop_score_min": 0.70}
    sl = _FakeStoploss(max_iter=2)
    with pytest.raises(StoplossExceeded) as ei:
        await M._select_anchor_by_nurture(
            cands, _DNA, _ROUTE, _FakeComfy(), "/tmp", th, _JOB, _FakeDB(), sl)
    assert ei.value.loop_type == "nurturing"


@pytest.mark.asyncio
async def test_nurture_no_passed_returns_none():
    cands = [_cand("A", 100, passed=False)]
    th = {"nurture_candidates": 2, "loop_score_min": 0.70}
    anchor, aqc = await M._select_anchor_by_nurture(
        cands, _DNA, _ROUTE, _FakeComfy(), "/tmp", th, _JOB, _FakeDB(), _FakeStoploss())
    assert anchor is None
