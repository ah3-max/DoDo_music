"""P1：功能段 QC 重生 + 停損逆境測試（不需 PG/ComfyUI）。

用 fake db/comfy/stoploss + monkeypatch run_audio_qc，驗證：
  - QC 永遠不合格 → 在停損上限內停下，raise StoplossExceeded("qc")。
  - 合格 → 回該段路徑，且該輪存為未落選 Asset。
"""
import pytest

from orchestrator.services import music as M
from orchestrator.stoploss import StoplossExceeded

TH = {"lufs_min": -24.0, "lufs_max": -9.0, "deviation_max": 0.10}


class _FakeDB:
    def __init__(self):
        self.added = []

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass

    async def commit(self):
        pass


class _FakeComfy:
    def __init__(self):
        self.calls = 0

    async def submit_and_fetch(self, endpoint, workflow_json, overrides, dest_dir):
        self.calls += 1
        return [f"/tmp/seg_{self.calls}.wav"]


class _FakeStoploss:
    """check() 在第 max 次 tick 後回 False（模擬達上限）。"""

    def __init__(self, max_iter):
        self.max_iter = max_iter
        self.ticks = 0

    def tick(self, job_id, loop_type, scope=None):
        self.ticks += 1

    async def check(self, job_id, loop_type, db, scope=None):
        return self.ticks < self.max_iter


class _Job:
    id = "J-0001"
    project_dir = "/tmp/proj"


_ROUTE = {"endpoint": "http://x", "workflow_json": {}}
_DNA = {"key": "C major", "tempo_bpm": 72, "mood": "calm"}


@pytest.mark.asyncio
async def test_functional_segment_always_fail_stops_at_limit(monkeypatch):
    async def _fail_qc(path, anchor_bpm=None, thresholds=None):
        return {"key": "C", "bpm": 200.0, "lufs": -3.0, "clipping": True,
                "silence": False, "loop_score": 0.2,
                "deviation_from_anchor": 0.9, "passed": False}

    monkeypatch.setattr(M, "run_audio_qc", _fail_qc)
    sl = _FakeStoploss(max_iter=4)

    with pytest.raises(StoplossExceeded) as ei:
        await M._gen_functional_segment_qc(
            "intro", _DNA, _ROUTE, _FakeComfy(), "/tmp/proj",
            72.0, TH, _Job(), _FakeDB(), sl,
        )
    assert ei.value.loop_type == "qc"
    assert sl.ticks == 4               # 剛好在上限停，未無限重生


@pytest.mark.asyncio
async def test_functional_segment_pass_returns_path(monkeypatch):
    async def _ok_qc(path, anchor_bpm=None, thresholds=None):
        return {"key": "C", "bpm": 72.0, "lufs": -14.0, "clipping": False,
                "silence": False, "loop_score": 0.9,
                "deviation_from_anchor": 0.02, "passed": True}

    monkeypatch.setattr(M, "run_audio_qc", _ok_qc)
    db = _FakeDB()
    path = await M._gen_functional_segment_qc(
        "outro", _DNA, _ROUTE, _FakeComfy(), "/tmp/proj",
        72.0, TH, _Job(), db, _FakeStoploss(max_iter=5),
    )
    assert path == "/tmp/seg_1.wav"
    # 存了一筆未落選、role=outro 的 Asset
    seg_assets = [a for a in db.added if getattr(a, "type", None) == "music"]
    assert len(seg_assets) == 1
    assert seg_assets[0].is_rejected is False
    assert seg_assets[0].meta["role"] == "outro"


# ── H-5（2026-09-14）：功能段 LUFS 下限 = lufs_min + segment_lufs_offset ──────
# 功能段（intro/outro/contrast）設計上較安靜，用主體下限判必死；offset 讀門檻表。

def _qc_by_lufs(seg_lufs: float):
    """回一個依「呼叫端傳入 thresholds.lufs_min」判定的 qc mock：
    lufs=seg_lufs，passed = (lufs_min <= seg_lufs <= lufs_max)。用來驗 offset 是否套用。"""
    async def _qc(path, anchor_bpm=None, thresholds=None):
        th = thresholds or {}
        lo = th.get("lufs_min", -24.0)
        hi = th.get("lufs_max", -9.0)
        passed = lo <= seg_lufs <= hi
        return {"key": "C", "bpm": 72.0, "lufs": seg_lufs, "clipping": False,
                "silence": False, "loop_score": 0.9,
                "deviation_from_anchor": 0.02, "passed": passed}
    return _qc


@pytest.mark.asyncio
async def test_segment_offset_zero_rejects_quiet_segment(monkeypatch):
    """offset=0 → seg lufs_min=-24 → -26 LUFS 段永遠不合格 → 停損。"""
    monkeypatch.setattr(M, "run_audio_qc", _qc_by_lufs(-26.0))
    th = {**TH, "segment_lufs_offset": 0.0}
    with pytest.raises(StoplossExceeded):
        await M._gen_functional_segment_qc(
            "contrast", _DNA, _ROUTE, _FakeComfy(), "/tmp/proj",
            72.0, th, _Job(), _FakeDB(), _FakeStoploss(max_iter=3),
        )


@pytest.mark.asyncio
async def test_segment_offset_default_accepts_quiet_segment(monkeypatch):
    """offset=-8 → seg lufs_min=-32 → 同一 -26 LUFS 段合格 → 回路徑。"""
    monkeypatch.setattr(M, "run_audio_qc", _qc_by_lufs(-26.0))
    th = {**TH, "segment_lufs_offset": -8.0}
    path = await M._gen_functional_segment_qc(
        "contrast", _DNA, _ROUTE, _FakeComfy(), "/tmp/proj",
        72.0, th, _Job(), _FakeDB(), _FakeStoploss(max_iter=5),
    )
    assert path == "/tmp/seg_1.wav"
