"""H-2（2026-09-14）：ComfyUI seed 只補缺、呼叫端指定則照用（meta.seed 可信）。

- comfy._randomize_seeds(workflow, overrides)：只補 overrides 未指定的純數值 seed。
- comfy.submit(..., randomize_missing_seed)：呼叫端指定的 seed 送出不變（比測台 FR-100）。
- music._seed_overrides / _merge_overrides：呼叫端每次塞亂數 seed 進 overrides。
"""
import pytest

from orchestrator.clients.comfy import ComfyClient
from orchestrator.services.music import _merge_overrides, _seed_overrides


def _wf():
    return {
        "4": {"class_type": "TextEncodeAceStepAudio1.5",
              "inputs": {"tags": "x", "bpm": 72, "seed": 0}},
        "7": {"class_type": "KSampler",
              "inputs": {"model": ["2", 0], "seed": 0, "steps": 8}},
        "9": {"class_type": "VAEDecodeAudio",
              "inputs": {"samples": ["7", 0]}},          # 無 seed 欄位
    }


# ── comfy._randomize_seeds ──────────────────────────────────────────────

def test_randomize_fills_missing_seeds(monkeypatch):
    import random
    monkeypatch.setattr(random, "randint", lambda a, b: 12345)
    wf = ComfyClient._randomize_seeds(_wf(), overrides={})
    assert wf["4"]["inputs"]["seed"] == 12345
    assert wf["7"]["inputs"]["seed"] == 12345


def test_randomize_respects_caller_seed(monkeypatch):
    import random
    monkeypatch.setattr(random, "randint", lambda a, b: 12345)
    # 呼叫端 overrides 指定 node 7 seed=999（已由 _apply_overrides 套進 workflow）
    wf = _wf()
    wf["7"]["inputs"]["seed"] = 999
    out = ComfyClient._randomize_seeds(wf, overrides={"7": {"inputs": {"seed": 999}}})
    assert out["7"]["inputs"]["seed"] == 999           # 尊重呼叫端
    assert out["4"]["inputs"]["seed"] == 12345          # 未指定 → 補亂數


def test_randomize_ignores_list_seed():
    wf = {"7": {"class_type": "KSampler", "inputs": {"seed": ["3", 0]}}}
    out = ComfyClient._randomize_seeds(wf, overrides={})
    assert out["7"]["inputs"]["seed"] == ["3", 0]       # 連線 list 形式不動


# ── comfy.submit ────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_submit_reproducible_when_seed_overridden(monkeypatch):
    """呼叫端把所有 seed 節點都指定同一 seed → 兩次送出的 workflow 完全相同（FR-100）。"""
    captured = []

    async def _cap(self, endpoint, workflow):
        captured.append(workflow)
        return "pid"

    monkeypatch.setattr(ComfyClient, "_submit_with_retry", _cap)
    c = ComfyClient()
    ov = {"4": {"inputs": {"seed": 555}}, "7": {"inputs": {"seed": 555}}}
    await c.submit("http://x", _wf(), ov)
    await c.submit("http://x", _wf(), ov)
    assert captured[0] == captured[1]
    assert captured[0]["7"]["inputs"]["seed"] == 555
    assert captured[0]["4"]["inputs"]["seed"] == 555


@pytest.mark.asyncio
async def test_submit_randomizes_when_seed_missing(monkeypatch):
    captured = []

    async def _cap(self, endpoint, workflow):
        captured.append(workflow)
        return "pid"

    monkeypatch.setattr(ComfyClient, "_submit_with_retry", _cap)
    import random
    monkeypatch.setattr(random, "randint", lambda a, b: 77)
    c = ComfyClient()
    await c.submit("http://x", _wf(), None)
    assert captured[0]["7"]["inputs"]["seed"] == 77


@pytest.mark.asyncio
async def test_submit_can_disable_randomize(monkeypatch):
    captured = []

    async def _cap(self, endpoint, workflow):
        captured.append(workflow)
        return "pid"

    monkeypatch.setattr(ComfyClient, "_submit_with_retry", _cap)
    c = ComfyClient()
    await c.submit("http://x", _wf(), None, randomize_missing_seed=False)
    assert captured[0]["7"]["inputs"]["seed"] == 0       # 原值不動


# ── music._seed_overrides / _merge_overrides ─────────────────────────────

def test_seed_overrides_covers_all_seed_nodes():
    ov = _seed_overrides(_wf(), 4242)
    assert ov["4"]["inputs"]["seed"] == 4242
    assert ov["7"]["inputs"]["seed"] == 4242
    assert "9" not in ov                                 # 無 seed 節點不列


def test_merge_overrides_combines_inputs():
    base = {"4": {"inputs": {"tags": "x", "bpm": 72}}}
    _merge_overrides(base, _seed_overrides(_wf(), 999))
    # 合併：既有 tags/bpm 保留，seed 加入（不整塊覆蓋）
    assert base["4"]["inputs"]["tags"] == "x"
    assert base["4"]["inputs"]["bpm"] == 72
    assert base["4"]["inputs"]["seed"] == 999
    assert base["7"]["inputs"]["seed"] == 999
