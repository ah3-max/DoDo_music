"""
S-015 基本音檔 QC（librosa）。

run_audio_qc(path, anchor_bpm) → dict 對應 QcResult 欄位。

v1 檢核項目：
  - BPM（beat_track）
  - Key（chroma_cqt argmax）
  - Clipping（max amplitude > 0.99）
  - Silence（max amplitude < 0.01）
  - Deviation from anchor BPM（可選，供素材家族一致性把關）

S-022 完整版（essentia LUFS / 音量正規化）在 Sprint 2。
"""
import asyncio
import logging
from typing import Optional

logger = logging.getLogger(__name__)

_NOTE_NAMES = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']


async def run_audio_qc(
    path: str,
    anchor_bpm: Optional[float] = None,
) -> dict:
    """
    非同步入口：在執行緒池跑同步 librosa（CPU-bound）。
    回傳 dict 可直接 unpack 成 QcResult 欄位。
    """
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, _qc_sync, path, anchor_bpm)


def _qc_sync(path: str, anchor_bpm: Optional[float]) -> dict:
    try:
        import librosa  # type: ignore
        import numpy as np
    except ImportError as e:
        logger.error("librosa not available: %s", e)
        return {"passed": False, "clipping": False, "silence": False, "bpm": None, "key": None}

    try:
        y, sr = librosa.load(path, sr=None, mono=True)
    except Exception as e:
        logger.error("librosa load failed (%s): %s", path, e)
        return {"passed": False, "clipping": False, "silence": True, "bpm": None, "key": None}

    # BPM
    try:
        tempo, _ = librosa.beat.beat_track(y=y, sr=sr)
        bpm = float(tempo) if not hasattr(tempo, '__len__') else float(tempo[0])
    except Exception:
        bpm = None

    # Key
    try:
        chroma = librosa.feature.chroma_cqt(y=y, sr=sr)
        key_idx = int(np.argmax(np.mean(chroma, axis=1)))
        detected_key = _NOTE_NAMES[key_idx]
    except Exception:
        detected_key = None

    # Clipping / Silence
    max_amp = float(np.max(np.abs(y)))
    clipping = max_amp > 0.99
    silence = max_amp < 0.01

    # Deviation from anchor BPM
    deviation: Optional[float] = None
    if anchor_bpm and anchor_bpm > 0 and bpm:
        deviation = abs(bpm - anchor_bpm) / anchor_bpm

    passed = not clipping and not silence

    return {
        "key": detected_key,
        "bpm": bpm,
        "clipping": clipping,
        "silence": silence,
        "deviation_from_anchor": deviation,
        "passed": passed,
    }
