"""P2：正負向節點定位 — 對真 workflow 斷言（不靠 CLIPTextEncode 順序）。"""
import json
import os

from orchestrator.services import video as V

_WF = os.path.join(os.path.dirname(__file__), "..", "workflows", "image", "qwen_image.json")


def _load():
    with open(_WF) as f:
        return json.load(f)


def test_locate_follows_sampler_links():
    wf = _load()
    pos, neg, snid = V._locate_prompt_nodes(wf)
    # KSampler 節點 7：positive→4、negative→5
    assert snid == "7"
    assert pos == "4"
    assert neg == "5"


def test_build_overrides_injects_positive_and_negative_on_right_nodes():
    wf = _load()
    ov = V._build_prompt_overrides(wf, "POS", 123, negative="NEG")
    assert ov["4"]["inputs"]["text"] == "POS"      # 正向進節點 4
    assert ov["5"]["inputs"]["text"] == "NEG"      # 負向進節點 5（而非靠順序猜）
    assert ov["7"]["inputs"]["seed"] == 123


def test_build_overrides_negative_optional():
    wf = _load()
    ov = V._build_prompt_overrides(wf, "POS", 123)
    assert "4" in ov and ov["4"]["inputs"]["text"] == "POS"
    assert "5" not in ov                            # 未給負向 → 不覆寫負向節點


def test_locate_fallback_to_clip_order_when_no_links():
    """sampler 無 positive/negative 接線 → fallback 用 CLIPTextEncode 順序。"""
    wf = {
        "1": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
        "3": {"class_type": "KSampler", "inputs": {"seed": 0}},
    }
    pos, neg, snid = V._locate_prompt_nodes(wf)
    assert (pos, neg, snid) == ("1", "2", "3")
