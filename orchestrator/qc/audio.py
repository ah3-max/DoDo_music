"""
S-015 基本 + S-022 完整音檔 QC（librosa + pyloudnorm）。

run_audio_qc(path, anchor_bpm, thresholds) → dict 對應 QcResult 欄位。

檢核項目：
  - BPM（beat_track）
  - Key（chroma_cqt argmax）
  - LUFS（integrated loudness，pyloudnorm；靜音回 None）
  - Clipping（max amplitude > 0.99）
  - Silence（max amplitude < 0.01）
  - loop_score（可循環性 0~1；首尾能量/音色相似度，D6，供育成/編排用）
  - Deviation from anchor BPM（可選，供素材家族一致性把關）

純函式設計（P1）：門檻由呼叫端以 `thresholds` dict 傳入（不在 QC 模組讀 DB），
以便單元測試直接帶門檻驗證，且門檻單一來源在 system_kv.DEFAULT_QC_THRESHOLDS。
"""
import asyncio
import logging
from typing import Optional

logger = logging.getLogger(__name__)

_NOTE_NAMES = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']

# thresholds 缺失時的保守 fallback（與 system_kv.DEFAULT_QC_THRESHOLDS 一致）。
# 這裡只放 QC 純函式會用到的鍵，避免在模組間硬耦合整份設定。
_FALLBACK_LUFS_MIN = -24.0
_FALLBACK_LUFS_MAX = -9.0
_FALLBACK_CLIP_RATIO_MAX = 0.001


async def run_audio_qc(
    path: str,
    anchor_bpm: Optional[float] = None,
    thresholds: Optional[dict] = None,
) -> dict:
    """
    非同步入口：在執行緒池跑同步 librosa（CPU-bound）。
    回傳 dict 可直接 unpack 成 QcResult 欄位。
    """
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, _qc_sync, path, anchor_bpm, thresholds)


def _loop_score(y, sr) -> Optional[float]:
    """可循環性 0~1（D6）：取首尾各 0.5 秒，比對 RMS 能量與 spectral centroid 相似度。

    純數值、不需模型。首尾能量與音色越接近 → 硬切成循環越不易露接縫。
    音檔太短（< 1.2 秒，不足取兩段 0.5 秒）→ 回 None。
    """
    import numpy as np
    win = int(0.5 * sr)
    if win <= 0 or len(y) < win * 2 + int(0.2 * sr):
        return None
    head, tail = y[:win], y[-win:]

    rms_head = float(np.sqrt(np.mean(head ** 2)))
    rms_tail = float(np.sqrt(np.mean(tail ** 2)))
    rms_ratio = 1.0 - abs(rms_head - rms_tail) / max(rms_head, rms_tail, 1e-6)

    try:
        import librosa  # type: ignore
        cen_head = float(np.mean(librosa.feature.spectral_centroid(y=head, sr=sr)))
        cen_tail = float(np.mean(librosa.feature.spectral_centroid(y=tail, sr=sr)))
        centroid_sim = 1.0 - abs(cen_head - cen_tail) / max(cen_head, cen_tail, 1e-6)
    except Exception:
        centroid_sim = rms_ratio  # 退化：只用能量

    score = 0.6 * rms_ratio + 0.4 * centroid_sim
    return max(0.0, min(1.0, score))


def _qc_sync(path: str, anchor_bpm: Optional[float] = None, thresholds: Optional[dict] = None) -> dict:
    th = thresholds or {}
    lufs_min = float(th.get("lufs_min", _FALLBACK_LUFS_MIN))
    lufs_max = float(th.get("lufs_max", _FALLBACK_LUFS_MAX))
    clip_ratio_max = float(th.get("clip_ratio_max", _FALLBACK_CLIP_RATIO_MAX))

    try:
        import librosa  # type: ignore
        import numpy as np
    except ImportError as e:
        logger.error("librosa not available: %s", e)
        return {"passed": False, "clipping": False, "silence": False,
                "bpm": None, "key": None, "lufs": None, "loop_score": None}

    try:
        y, sr = librosa.load(path, sr=None, mono=True)
    except Exception as e:
        logger.error("librosa load failed (%s): %s", path, e)
        return {"passed": False, "clipping": False, "silence": True,
                "bpm": None, "key": None, "lufs": None, "loop_score": None}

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
    # clipping（2026-09-14 改判準）：原本 `max_amp > 0.99` 是「單點超標就算削波」，
    # 對 ACE-Step 產的 mp3 太嚴 —— 有損壓縮解碼後的 inter-sample peak 微幅超過 1.0
    # 是正常現象。J-0020 實測：00022 peak 1.0052 但超標樣本只佔 0.05%、
    # 00024 peak 1.0707 佔 0.00375% —— 聽感上沒有削波，卻雙雙被判不合格，
    # 導致「no QC-passing candidate」整個 job 失敗。而且編排階段本來就有響度標準化。
    # 改看「持續性」：超標樣本要佔到 clip_ratio_max（預設 0.1%）以上才算真的削波。
    # 門檻讀 thresholds["clip_ratio_max"]（system_kv.DEFAULT_QC_THRESHOLDS 單一來源），
    # 不在此寫死（H-4/2026-09-14）。
    max_amp = float(np.max(np.abs(y))) if len(y) else 0.0
    over_ratio = float(np.mean(np.abs(y) > 0.99)) if len(y) else 0.0
    clipping = over_ratio > clip_ratio_max
    silence = max_amp < 0.01

    # LUFS（integrated loudness）。靜音/極短檔會回 -inf → 轉 None 並視為 silence。
    lufs: Optional[float] = None
    try:
        import pyloudnorm as pyln  # type: ignore
        meter = pyln.Meter(sr)
        val = float(meter.integrated_loudness(y))
        if val == float("-inf") or np.isnan(val) or np.isinf(val):
            lufs = None
            silence = True
        else:
            lufs = val
    except ImportError as e:
        logger.warning("pyloudnorm not available: %s（lufs=None）", e)
    except Exception as e:
        logger.warning("LUFS 量測失敗 (%s): %s", path, e)

    # loop_score（可循環性）
    try:
        loop_score = _loop_score(y, sr)
    except Exception:
        loop_score = None

    # Deviation from anchor BPM —— 容忍 half/double tempo（2026-09-14）
    #
    # librosa 的 beat tracking 對弱拍音樂（lofi / ambient / 只有 brush drums）
    # 很容易測出 2× 或 0.5× 的倍頻。J-0018 實測同一批 ACE-Step 候選：
    #   74.0 / 75.0 / 76.0 / 100.4 / 148.0 / 152.0 BPM
    # 其中 148≈74×2、152≈76×2、150≈75×2 —— 音樂本身都是 ~75 BPM（生成時
    # 已透過 TextEncodeAceStepAudio1.5 的 bpm 欄鎖定），是「量」出來的數字翻倍。
    # 原本直接比 |bpm - anchor| / anchor，148 對 75 算出 0.97 >> deviation_max 0.10
    # → 功能段（intro/outro/contrast）永遠判不合格 → 重生到 qc 停損上限 → 整個 job error。
    # 節拍偏離要看「同一個節拍格」，所以一併試 half/double，取最小偏離。
    deviation: Optional[float] = None
    if anchor_bpm and anchor_bpm > 0 and bpm:
        deviation = min(
            abs(cand - anchor_bpm) / anchor_bpm
            for cand in (bpm, bpm * 2.0, bpm / 2.0)
        )

    # passed：不爆音、不靜音，且 LUFS 落在合格區間（LUFS 取不到 → 不合格，fail-closed）
    lufs_ok = lufs is not None and lufs_min <= lufs <= lufs_max
    passed = (not clipping) and (not silence) and lufs_ok

    return {
        "key": detected_key,
        "bpm": bpm,
        "lufs": lufs,
        "clipping": clipping,
        "silence": silence,
        "loop_score": loop_score,
        "deviation_from_anchor": deviation,
        "passed": passed,
    }
