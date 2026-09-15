"""P1/S-022 音檔 QC 純函式測試（LUFS / loop_score / passed 門檻）。

合成 wav（numpy 正弦波寫 wave），不需 ComfyUI/DB。
"""
import math
import os
import wave

import numpy as np
import pytest

from orchestrator.qc.audio import run_audio_qc

SR = 22050
TH = {"lufs_min": -24.0, "lufs_max": -9.0, "deviation_max": 0.10}


def _write_wav(path: str, y: np.ndarray, sr: int = SR):
    y = np.clip(y, -1.0, 1.0)
    pcm = (y * 32767).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())
    return path


def _sine(secs: float, freq: float = 220.0, amp: float = 0.3, sr: int = SR):
    t = np.linspace(0, secs, int(secs * sr), endpoint=False)
    return amp * np.sin(2 * math.pi * freq * t)


@pytest.mark.asyncio
async def test_lufs_reasonable_and_passes(tmp_path):
    p = _write_wav(str(tmp_path / "tone.wav"), _sine(4.0, amp=0.3))
    r = await run_audio_qc(p, thresholds=TH)
    assert r["lufs"] is not None
    assert -30 < r["lufs"] < 0        # 合理範圍
    assert r["clipping"] is False
    assert r["silence"] is False


@pytest.mark.asyncio
async def test_silence_lufs_none(tmp_path):
    p = _write_wav(str(tmp_path / "sil.wav"), np.zeros(int(3.0 * SR)))
    r = await run_audio_qc(p, thresholds=TH)
    assert r["lufs"] is None
    assert r["silence"] is True
    assert r["passed"] is False


@pytest.mark.asyncio
async def test_clipping_fails(tmp_path):
    p = _write_wav(str(tmp_path / "clip.wav"), _sine(3.0, amp=1.0))
    r = await run_audio_qc(p, thresholds=TH)
    assert r["clipping"] is True
    assert r["passed"] is False


@pytest.mark.asyncio
async def test_loop_score_high_for_uniform(tmp_path):
    """首尾同能量同音色 → loop_score 接近 1。"""
    p = _write_wav(str(tmp_path / "uni.wav"), _sine(4.0, amp=0.3))
    r = await run_audio_qc(p, thresholds=TH)
    assert r["loop_score"] is not None
    assert r["loop_score"] > 0.8


@pytest.mark.asyncio
async def test_loop_score_low_for_tail_silence(tmp_path):
    """尾段靜音 → 首尾能量落差大 → loop_score 明顯低於首尾一致者。"""
    body = _sine(3.5, amp=0.3)
    tail = np.zeros(int(0.5 * SR))
    p = _write_wav(str(tmp_path / "fade.wav"), np.concatenate([body, tail]))
    r = await run_audio_qc(p, thresholds=TH)
    assert r["loop_score"] is not None
    assert r["loop_score"] < 0.5


@pytest.mark.asyncio
async def test_deviation_from_anchor(tmp_path):
    p = _write_wav(str(tmp_path / "tone.wav"), _sine(4.0))
    r = await run_audio_qc(p, anchor_bpm=120.0, thresholds=TH)
    if r["bpm"]:
        assert r["deviation_from_anchor"] is not None
        assert r["deviation_from_anchor"] >= 0.0


# ── H-4（2026-09-14）：削波改「超標比例」+ BPM 容忍倍頻 ──────────────────

def _sparse_over(secs: float, over_frac: float, base_amp: float = 0.3, sr: int = SR):
    """base 正弦（不觸 0.99）上，把 over_frac 比例的樣本設成 1.0（>0.99）。"""
    y = _sine(secs, amp=base_amp, sr=sr)
    n = len(y)
    k = int(round(n * over_frac))
    if k:
        idx = np.linspace(0, n - 1, k).astype(int)
        y[idx] = 1.0
    return y


@pytest.mark.asyncio
async def test_clip_ratio_below_threshold_not_clipping(tmp_path):
    """0.05% 樣本超標（< 預設 0.1%）→ 不判削波（ACE mp3 微超屬正常）。"""
    y = _sparse_over(2.0, over_frac=0.0005)
    p = _write_wav(str(tmp_path / "micro.wav"), y)
    r = await run_audio_qc(p, thresholds=TH)   # TH 無 clip_ratio_max → fallback 0.001
    assert r["clipping"] is False


@pytest.mark.asyncio
async def test_clip_ratio_above_threshold_is_clipping(tmp_path):
    """1% 樣本超標（> 0.1%）→ 判削波。"""
    y = _sparse_over(2.0, over_frac=0.01)
    p = _write_wav(str(tmp_path / "over.wav"), y)
    r = await run_audio_qc(p, thresholds=TH)
    assert r["clipping"] is True


@pytest.mark.asyncio
async def test_clip_ratio_threshold_is_configurable(tmp_path):
    """同一 0.05% 訊號：把 clip_ratio_max 收到 0.0001 → 反而判削波（門檻可調）。"""
    y = _sparse_over(2.0, over_frac=0.0005)
    p = _write_wav(str(tmp_path / "micro2.wav"), y)
    r = await run_audio_qc(p, thresholds={**TH, "clip_ratio_max": 0.0001})
    assert r["clipping"] is True


@pytest.mark.asyncio
async def test_bpm_half_double_tolerance(monkeypatch):
    """beat_track 量出 148（=74×2）而錨點 75 → 取倍頻最小偏離 ≈ 0.013，不再誤判。"""
    import librosa

    def _fake_beat_track(y=None, sr=None, **kw):
        return np.array([148.0]), None

    monkeypatch.setattr(librosa.beat, "beat_track", _fake_beat_track)

    from orchestrator.qc.audio import _qc_sync
    # 造一段真實可載入的短 wav（beat_track 已被替換，只需可 load）。
    import tempfile, os
    with tempfile.TemporaryDirectory() as d:
        p = _write_wav(os.path.join(d, "t.wav"), _sine(2.0, amp=0.3))
        r = _qc_sync(p, anchor_bpm=75.0, thresholds=TH)
    assert r["bpm"] == 148.0
    assert r["deviation_from_anchor"] == pytest.approx(0.0133, abs=0.002)
