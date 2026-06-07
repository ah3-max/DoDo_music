"""
S-013~016 純邏輯單元測試（不需 DB / ffmpeg / ComfyUI，可立即 `pytest` 跑）。

守的是「改壞會紅」的純函式行為；外部相依（ffmpeg/ComfyUI/DB）的流程在
tests/test_s13_16_integration.py（B1/B2）。

接手者可依此檔的模式繼續加案例（檔尾有 TODO 清單）。
"""
import os
from types import SimpleNamespace

import pytest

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
# TODO（接手者可續加）：
#   - qc/audio.py run_audio_qc：mock librosa.load/beat_track/chroma_cqt，
#     測 clipping / silence / passed / deviation_from_anchor（見施作清單 §A3）
#   - music._arrange_music 的補長次數：建議先抽純函式 _plan_main_repeats() 再測（§A2）
#   - packaging.run_copy_stage：mock LLM + tmp_path，測 ready/ 檔案落地（§A4）
# ──────────────────────────────────────────────────────────────────────────
