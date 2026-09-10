"""P4：loudnorm helpers — mock run_ffmpeg 斷言參數（段落單趟 / 整段雙趟 measured_*）。"""
import json

import pytest

from orchestrator.services import music as M


def _args_str(args):
    return " ".join(str(a) for a in args)


@pytest.mark.asyncio
async def test_normalize_segment_single_pass(monkeypatch):
    calls = []
    async def _ff(*args, timeout=14400.0):
        calls.append(args)
        return 0, ""
    monkeypatch.setattr(M, "run_ffmpeg", _ff)

    ok = await M._normalize_segment("/in.wav", "/out.wav")
    assert ok is True
    assert len(calls) == 1                         # 單趟
    s = _args_str(calls[0])
    assert "loudnorm=I=-14:TP=-1.5:LRA=11" in s
    assert "measured_" not in s                     # 段落級不帶 measured_


@pytest.mark.asyncio
async def test_normalize_master_two_pass_with_measured(monkeypatch, tmp_path):
    measured = {"input_i": "-20.0", "input_tp": "-3.0",
                "input_lra": "7.0", "input_thresh": "-30.0"}
    calls = []
    async def _ff(*args, timeout=14400.0):
        calls.append(args)
        # 第一趟（量測）回傳含 JSON 的 stderr
        if "print_format=json" in _args_str(args):
            return 0, "some log\n" + json.dumps(measured) + "\n"
        return 0, ""
    monkeypatch.setattr(M, "run_ffmpeg", _ff)

    out = str(tmp_path / "master.aac")
    ok = await M._normalize_master("/in.wav", out)
    assert ok is True
    assert len(calls) == 2                          # 量測 + 套用
    assert "print_format=json" in _args_str(calls[0])
    s2 = _args_str(calls[1])
    assert "measured_I=-20.0" in s2 and "measured_TP=-3.0" in s2
    assert "measured_thresh=-30.0" in s2 and "linear=true" in s2


@pytest.mark.asyncio
async def test_normalize_master_without_measurement_falls_back(monkeypatch, tmp_path):
    calls = []
    async def _ff(*args, timeout=14400.0):
        calls.append(args)
        return 0, "no json here"                    # 量測失敗
    monkeypatch.setattr(M, "run_ffmpeg", _ff)

    out = str(tmp_path / "m.aac")
    ok = await M._normalize_master("/in.wav", out)
    assert ok is True
    assert "measured_" not in _args_str(calls[1])   # 無量測 → 不帶 measured_
