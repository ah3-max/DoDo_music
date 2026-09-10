"""
S-013~016 純邏輯單元測試（不需 DB / ffmpeg / ComfyUI，可立即 `pytest` 跑）。

守的是「改壞會紅」的純函式行為；外部相依（ffmpeg/ComfyUI/DB）的流程在
tests/test_s13_16_integration.py（B1/B2）。

接手者可依此檔的模式繼續加案例（檔尾有 TODO 清單）。
"""
import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest

from orchestrator.qc.audio import _qc_sync
from orchestrator.services import music as M
from orchestrator.services import video as V
from tests.support_s13_16 import FakeLLM, SAMPLE_VISUAL_STYLE, WF_IMAGE, WF_VIDEO, write_noise_png


# ──────────────────────────────────────────────────────────────────────────
# S-013 video.py — prompt / overrides / 初篩
# ──────────────────────────────────────────────────────────────────────────

def test_build_image_prompt_includes_style_parts():
    p = V._build_image_prompt(SAMPLE_VISUAL_STYLE)
    assert "snowy cabin at night" in p
    assert "deep blue" in p and "color palette" in p
    assert "falling snow" in p
    assert "cinematic" in p          # 固定品質字尾


def test_build_image_prompt_empty_style_still_has_quality_tail():
    p = V._build_image_prompt({})
    assert "high quality" in p and "detailed" in p


def test_build_prompt_overrides_targets_clip_and_sampler():
    ov = V._build_prompt_overrides(WF_IMAGE, "a prompt", 12345)
    assert ov["1"]["inputs"]["text"] == "a prompt"     # CLIPTextEncode 節點
    assert ov["2"]["inputs"]["seed"] == 12345          # KSampler 節點


def test_build_img2video_overrides_sets_loadimage():
    ov = V._build_img2video_overrides(WF_VIDEO, "uploaded.png")
    assert ov["1"]["inputs"]["image"] == "uploaded.png"


def test_basic_image_filter_accepts_valid_and_rejects_small_or_missing(tmp_path):
    good = write_noise_png(str(tmp_path / "good.png"))
    assert V._basic_image_filter(good) is True

    tiny = str(tmp_path / "tiny.png")
    with open(tiny, "wb") as f:
        f.write(b"x" * 100)                              # < 10KB
    assert V._basic_image_filter(tiny) is False

    assert V._basic_image_filter(str(tmp_path / "nope.png")) is False


# ──────────────────────────────────────────────────────────────────────────
# S-013 video.py — 選冠軍（含 D4：LLM 失敗/界外時 fallback 回 0）
# ──────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_select_winner_single_candidate_returns_zero_without_llm():
    dna = SimpleNamespace(visual_style=SAMPLE_VISUAL_STYLE)
    # 單張時直接回 0，不會呼叫 LLM
    assert await V._llm_select_winner(dna, ["only.png"], db=None) == 0


@pytest.mark.asyncio
async def test_select_winner_uses_llm_index(monkeypatch):
    dna = SimpleNamespace(visual_style=SAMPLE_VISUAL_STYLE)
    monkeypatch.setattr(V, "get_llm_client",
                        lambda: FakeLLM({"評審": '{"winner_index": 2, "reason": "x"}'}))
    idx = await V._llm_select_winner(dna, ["a.png", "b.png", "c.png", "d.png"], db=None)
    assert idx == 2


@pytest.mark.asyncio
async def test_select_winner_falls_back_to_zero_on_llm_failure(monkeypatch):
    """D4：評審 LLM 失敗時不可炸，回 0（目前行為＝『假評審也標第 0 張』）。"""
    dna = SimpleNamespace(visual_style=SAMPLE_VISUAL_STYLE)
    monkeypatch.setattr(V, "get_llm_client", lambda: FakeLLM(raise_on=["評審"]))
    assert await V._llm_select_winner(dna, ["a.png", "b.png", "c.png"], db=None) == 0


@pytest.mark.asyncio
async def test_select_winner_out_of_range_index_falls_back_to_zero(monkeypatch):
    dna = SimpleNamespace(visual_style=SAMPLE_VISUAL_STYLE)
    monkeypatch.setattr(V, "get_llm_client",
                        lambda: FakeLLM({"評審": '{"winner_index": 99}'}))
    assert await V._llm_select_winner(dna, ["a.png", "b.png"], db=None) == 0


# ──────────────────────────────────────────────────────────────────────────
# S-015 music.py — music DNA prompt / 製作人 fallback
# ──────────────────────────────────────────────────────────────────────────

def test_music_dna_to_prompt_assembles_fields():
    p = M._music_dna_to_prompt({
        "mood": "calm", "instrumentation": ["piano", "harp"],
        "key": "C major", "tempo_bpm": 72,
    })
    assert "calm" in p and "piano" in p and "C major key" in p and "72 BPM" in p


def test_music_dna_to_prompt_empty_uses_default():
    assert M._music_dna_to_prompt({}) == "relaxing background music"


# ──────────────────────────────────────────────────────────────────────────
# S-000 Step 4.5 — music overrides 對 ACE-Step 1.5 結構化節點的 B 案完整映射
#   ACE 主提示詞欄是 tags（非 text）、另吃結構化 bpm/keyscale；其餘 music 模型回退通用文字節點。
# ──────────────────────────────────────────────────────────────────────────

_WF_ACE = {
    "1": {"class_type": "TextEncodeAceStepAudio1.5",
          "inputs": {"tags": "", "bpm": 0, "keyscale": "", "lyrics": ""}},
    "2": {"class_type": "SaveAudioMP3", "inputs": {}},
}
_WF_CLIP_MUSIC = {"9": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}}}


def test_build_music_overrides_ace_maps_tags_bpm_keyscale():
    # key 'A Minor'(大寫 M) 經正規化 → 合法 'A minor'；bpm 轉 INT
    ov = M._build_music_overrides(_WF_ACE, "lo-fi chill", {"tempo_bpm": 90, "key": "A Minor"})
    assert ov["1"]["inputs"]["tags"] == "lo-fi chill"      # 主提示詞 → tags（非 text）
    assert ov["1"]["inputs"]["bpm"] == 90 and isinstance(ov["1"]["inputs"]["bpm"], int)
    assert ov["1"]["inputs"]["keyscale"] == "A minor"      # 正規化大小寫
    assert "text" not in ov["1"]["inputs"]                 # 不誤塞 text


def test_build_music_overrides_ace_keyscale_normalize_or_drop():
    # 正規化對應到 ACE COMBO 才塞、對應不到留預設（防 value_not_in_list）
    f = lambda key: M._build_music_overrides(_WF_ACE, "x", {"key": key})["1"]["inputs"]
    assert f("c major")["keyscale"] == "C major"           # root 大寫、quality 小寫
    assert f("F# minor")["keyscale"] == "F# minor"         # 升記號保留
    assert "keyscale" not in f("C# dorian")                # 非 major/minor → 不塞
    assert "keyscale" not in f("Am")                       # 無 quality 詞 → 不塞
    assert "keyscale" not in f("Z major")                  # root 不在清單 → 不塞


def test_build_music_overrides_ace_missing_dna_only_tags():
    # 缺 bpm/key → 只塞 tags，不塞缺欄、不報錯；music_dna 省略亦同
    assert M._build_music_overrides(_WF_ACE, "ambient", {})["1"]["inputs"] == {"tags": "ambient"}
    assert M._build_music_overrides(_WF_ACE, "ambient")["1"]["inputs"] == {"tags": "ambient"}


def test_build_music_overrides_ace_bpm_to_int():
    ov = M._build_music_overrides(_WF_ACE, "x", {"tempo_bpm": "120"})   # str/float BPM → INT
    assert ov["1"]["inputs"]["bpm"] == 120 and isinstance(ov["1"]["inputs"]["bpm"], int)


def test_build_music_overrides_generic_clip_fallback():
    ov = M._build_music_overrides(_WF_CLIP_MUSIC, "piano", {"tempo_bpm": 72, "key": "C major"})
    assert ov["9"]["inputs"] == {"text": "piano"}          # 非 ACE → 回退通用文字節點塞 text


@pytest.mark.asyncio
async def test_build_music_dna_fallback_when_llm_fails(monkeypatch):
    """製作人 LLM 失敗時回退用影片 DNA，不可炸。"""
    monkeypatch.setattr(M, "get_llm_client", lambda: FakeLLM(raise_on=["製作人"]))
    dna = SimpleNamespace(key="C", bpm=72, instruments=["piano", "strings"],
                          mood="calm cozy", atmosphere_to_dynamics={"calm": "soft"})
    out = await M._build_music_dna(dna, db=None)
    assert out["key"] == "C"
    assert out["tempo_bpm"] == 72
    assert out["instrumentation"] == ["piano", "strings"]
    assert out["mood"] == "calm cozy"


@pytest.mark.asyncio
async def test_build_music_dna_uses_llm_when_ok(monkeypatch):
    monkeypatch.setattr(M, "get_llm_client", lambda: FakeLLM(
        {"製作人": '{"key":"D minor","tempo_bpm":90,"instrumentation":["harp"],"mood":"melancholy"}'}))
    dna = SimpleNamespace(key="C", bpm=72, instruments=["piano"],
                          mood="calm", atmosphere_to_dynamics={})
    out = await M._build_music_dna(dna, db=None)
    assert out["key"] == "D minor" and out["tempo_bpm"] == 90


# ──────────────────────────────────────────────────────────────────────────
# §A3  qc/audio.py — run_audio_qc（_qc_sync）
#
# 策略：patch sys.modules['librosa'] 注入 MagicMock；numpy 用真實版本跑計算，
# 確保 clipping/silence 門檻、key argmax、deviation 公式都真正被走到。
# async wrapper run_audio_qc 只是 run_in_executor 殼，不含業務邏輯，不另測。
# ──────────────────────────────────────────────────────────────────────────

def _fake_librosa(y: np.ndarray, sr: int = 44100, bpm: float = 120.0,
                  key_idx: int = 0, load_raises: bool = False) -> MagicMock:
    lib = MagicMock()
    if load_raises:
        lib.load.side_effect = Exception("load failed")
    else:
        lib.load.return_value = (y, sr)
    lib.beat.beat_track.return_value = (np.array([bpm]), np.array([]))
    chroma = np.zeros((12, 50))
    chroma[key_idx, :] = 1.0
    lib.feature.chroma_cqt.return_value = chroma
    return lib


def _fake_pyloudnorm(lufs: float = -14.0) -> MagicMock:
    """假 pyloudnorm：Meter(sr).integrated_loudness(y) → 固定 lufs（預設 -14，落在合格區間）。

    真 pyloudnorm 是 C-extension，patch.dict 反覆載入會撞 'cannot load module more than
    once'；這裡以 MagicMock 隔離，讓 LUFS 值可控、與 librosa 一樣走 mock。
    """
    pyln = MagicMock()
    pyln.Meter.return_value.integrated_loudness.return_value = lufs
    return pyln


def _run_qc(y: np.ndarray, anchor_bpm=None, lufs: float = -14.0,
            thresholds=None, **kw) -> dict:
    lib = _fake_librosa(y, **kw)
    th = thresholds if thresholds is not None else {"lufs_min": -24.0, "lufs_max": -9.0}
    with __import__("unittest.mock", fromlist=["patch"]).patch.dict(
        sys.modules, {"librosa": lib, "pyloudnorm": _fake_pyloudnorm(lufs)}
    ):
        return _qc_sync("/fake/track.wav", anchor_bpm, th)


# clipping / silence / passed

def test_audio_qc_clipping_sets_passed_false():
    y = np.full(22050, 0.995, dtype=np.float32)   # max > 0.99
    r = _run_qc(y)
    assert r["clipping"] is True
    assert r["silence"] is False
    assert r["passed"] is False


def test_audio_qc_silence_sets_passed_false():
    y = np.full(22050, 0.005, dtype=np.float32)   # max < 0.01
    r = _run_qc(y)
    assert r["silence"] is True
    assert r["clipping"] is False
    assert r["passed"] is False


def test_audio_qc_normal_amplitude_passes():
    y = np.full(22050, 0.5, dtype=np.float32)
    r = _run_qc(y)
    assert r["passed"] is True
    assert r["clipping"] is False
    assert r["silence"] is False


# key detection

def test_audio_qc_key_detected_by_chroma_argmax():
    # key_idx=2 → 'D'
    r = _run_qc(np.full(22050, 0.5, dtype=np.float32), key_idx=2)
    assert r["key"] == "D"


def test_audio_qc_key_c_sharp():
    r = _run_qc(np.full(22050, 0.5, dtype=np.float32), key_idx=1)
    assert r["key"] == "C#"


# BPM / deviation

def test_audio_qc_bpm_returned():
    r = _run_qc(np.full(22050, 0.5, dtype=np.float32), bpm=90.0)
    assert r["bpm"] == pytest.approx(90.0)


def test_audio_qc_deviation_from_anchor_calculated():
    # bpm=132, anchor=120 → |132-120|/120 = 0.1
    r = _run_qc(np.full(22050, 0.5, dtype=np.float32), bpm=132.0, anchor_bpm=120.0)
    assert r["deviation_from_anchor"] == pytest.approx(0.1)


def test_audio_qc_no_anchor_bpm_skips_deviation():
    r = _run_qc(np.full(22050, 0.5, dtype=np.float32), bpm=120.0, anchor_bpm=None)
    assert r["deviation_from_anchor"] is None


def test_audio_qc_anchor_zero_skips_deviation():
    # anchor=0 時不算 deviation，避免除零（見 qc/audio.py L72 guard）
    r = _run_qc(np.full(22050, 0.5, dtype=np.float32), bpm=120.0, anchor_bpm=0.0)
    assert r["deviation_from_anchor"] is None


# error paths

def test_audio_qc_load_failure_returns_safe_dict():
    lib = _fake_librosa(np.zeros(1), load_raises=True)
    from unittest.mock import patch
    with patch.dict(sys.modules, {"librosa": lib}):
        r = _qc_sync("/bad/path.wav", None)
    assert r["passed"] is False
    assert r["silence"] is True
    assert r["bpm"] is None
    assert r["key"] is None


def test_audio_qc_librosa_import_error_returns_safe_dict():
    # sys.modules[key]=None → import key 拋 ImportError（Python 標準行為）
    from unittest.mock import patch
    with patch.dict(sys.modules, {"librosa": None}):
        r = _qc_sync("/any/path.wav", None)
    assert r["passed"] is False
    assert r["bpm"] is None
    assert r["key"] is None


# ──────────────────────────────────────────────────────────────────────────
# A-2b  music._plan_main_repeats — 補長次數純函式（S-016）
# ──────────────────────────────────────────────────────────────────────────

def test_plan_main_repeats_math():
    from orchestrator.services.music import _plan_main_repeats
    assert _plan_main_repeats(60, 10) == 6
    assert _plan_main_repeats(60, 10, intro_dur=5, outro_dur=5) == 5     # 50/10
    assert _plan_main_repeats(60, 7) == 9                                # ceil(60/7)
    assert _plan_main_repeats(5, 0) == 5                                 # 防除零：anchor→1
    assert _plan_main_repeats(60, 10, intro_dur=100) == 0                # intro 已超長


# ──────────────────────────────────────────────────────────────────────────
# A-2a  packaging.run_copy_stage — 文案寫檔 + Asset（S-017）
# ──────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_copy_stage_writes_files_and_asset(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock, MagicMock
    from orchestrator.services import packaging as P

    dna = SimpleNamespace(copy_framework="架構X", mood="calm", references=["lofi"])
    res = MagicMock()
    res.scalar_one_or_none.return_value = dna
    db = AsyncMock()
    db.execute = AsyncMock(return_value=res)
    db.add = MagicMock()        # 同步：避免 AsyncMock 讓 db.add(...) 變未 await 的 coroutine
    job = SimpleNamespace(id="J-0001", title="t", project_dir=str(tmp_path),
                          length_target_min=60)
    monkeypatch.setattr(P, "get_llm_client", lambda: FakeLLM(
        {"文案": '{"title":"標題A","body":"內文","tags":["a","b"],"hashtags":["#x"]}'}))

    assert await P.run_copy_stage(job, db) is True
    ready = tmp_path / "ready"
    assert (ready / "title.txt").read_text(encoding="utf-8") == "標題A"
    assert (ready / "tags.txt").exists() and (ready / "copy.json").exists()
    db.add.assert_called()


@pytest.mark.asyncio
async def test_copy_stage_returns_false_on_bad_json(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock, MagicMock
    from orchestrator.services import packaging as P

    dna = SimpleNamespace(copy_framework="x", mood="calm", references=[])
    res = MagicMock()
    res.scalar_one_or_none.return_value = dna
    db = AsyncMock()
    db.execute = AsyncMock(return_value=res)
    job = SimpleNamespace(id="J-0002", title="t", project_dir=str(tmp_path),
                          length_target_min=60)
    monkeypatch.setattr(P, "get_llm_client", lambda: FakeLLM({"文案": "這不是 JSON"}))

    assert await P.run_copy_stage(job, db) is False
