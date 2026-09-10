"""P4：_arrange_family 串接 — plan_arrangement → 段落級/整段響度（mock IO）。"""
import pytest

from orchestrator.services import music as M


@pytest.mark.asyncio
async def test_arrange_family_normalizes_and_masters(monkeypatch, tmp_path):
    seg_calls = []
    master_calls = []

    async def _probe(*a):
        return 0, '{"format":{"duration":"30.0"}}', ""
    async def _ff(*a, timeout=14400.0):
        return 0, ""
    async def _nseg(inp, out):
        seg_calls.append((inp, out)); return True
    async def _nmaster(inp, out):
        master_calls.append((inp, out)); return True

    monkeypatch.setattr(M, "run_ffprobe", _probe)
    monkeypatch.setattr(M, "run_ffmpeg", _ff)
    monkeypatch.setattr(M, "_normalize_segment", _nseg)
    monkeypatch.setattr(M, "_normalize_master", _nmaster)

    segs = {"main": "/m.wav", "intro": "/i.wav", "outro": "/o.wav",
            "variation": "/v.wav", "extension": "/e.wav", "contrast": "/c.wav"}
    out = str(tmp_path / "full.aac")
    ok = await M._arrange_family(segs, 300, out)
    assert ok is True
    assert len(seg_calls) == 6                    # 每個 unique 段落級標準化一次
    assert len(master_calls) == 1                 # 整段雙趟由 _normalize_master 承載
    assert master_calls[0][1] == out


@pytest.mark.asyncio
async def test_arrange_family_no_main_returns_false():
    ok = await M._arrange_family({"intro": "/i.wav"}, 300, "/out.aac")
    assert ok is False
