"""H-1 / D-043（2026-09-14）：影片底片預設靜態圖 clip（BGM_VIDEO_MODE=static）。

_make_static_clip 用 ffmpeg -loop 1 把冠軍圖做成短 clip；static 模式不叫 ComfyUI、
首尾幀相似度恆通過。此檔為純單元（mock run_ffmpeg），不需 DB／真 ffmpeg。
run_video_stage 的 static/wan 分支行為在 test_s13_16_integration.py（DB fixture）覆蓋。
"""
import pytest

from orchestrator.services import video as V


@pytest.mark.asyncio
async def test_make_static_clip_ffmpeg_args(monkeypatch):
    calls = []

    async def _fake_ffmpeg(*args, timeout=14400.0):
        calls.append(list(args))
        return 0, ""

    monkeypatch.setattr(V, "run_ffmpeg", _fake_ffmpeg)
    ok = await V._make_static_clip("/tmp/win.png", "/tmp/out.mp4", secs=6)
    assert ok is True
    assert len(calls) == 1
    args = calls[0]
    # -loop 1 靜態輸入、-t 6 秒、偶數化尺寸、yuv420p（libx264 相容）
    assert args[args.index("-loop") + 1] == "1"
    assert args[args.index("-t") + 1] == "6"
    assert args[args.index("-vf") + 1] == "scale=trunc(iw/2)*2:trunc(ih/2)*2"
    assert args[args.index("-pix_fmt") + 1] == "yuv420p"
    assert args[-1] == "/tmp/out.mp4"


@pytest.mark.asyncio
async def test_make_static_clip_returns_false_on_ffmpeg_error(monkeypatch):
    async def _fail_ffmpeg(*args, timeout=14400.0):
        return 1, "boom"

    monkeypatch.setattr(V, "run_ffmpeg", _fail_ffmpeg)
    assert await V._make_static_clip("/tmp/win.png", "/tmp/out.mp4") is False


def test_video_mode_default_is_static():
    # D-043：預設靜態；動態為可選 BGM_VIDEO_MODE=wan（未設環境變數時 = static）。
    import os
    assert os.environ.get("BGM_VIDEO_MODE") in (None, "", "static")
    assert V.VIDEO_MODE == "static"
    assert V.STATIC_CLIP_SECS == 6
