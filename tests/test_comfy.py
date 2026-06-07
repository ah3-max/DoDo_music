from orchestrator.clients.comfy import ComfyClient


def test_apply_overrides_sets_input_and_keeps_original():
    wf = {"3": {"inputs": {"seed": 1}}}
    out = ComfyClient._apply_overrides(wf, {"3": {"inputs": {"seed": 42}}})
    assert out["3"]["inputs"]["seed"] == 42
    assert wf["3"]["inputs"]["seed"] == 1          # deep copy，原物件未被改


def test_apply_overrides_unknown_node_ignored():
    wf = {"3": {"inputs": {"seed": 1}}}
    out = ComfyClient._apply_overrides(wf, {"99": {"inputs": {"x": 1}}})
    assert "99" not in out and out["3"]["inputs"]["seed"] == 1


def test_apply_overrides_empty_returns_copy():
    wf = {"3": {"inputs": {"seed": 1}}}
    out = ComfyClient._apply_overrides(wf, {})
    assert out == wf and out is not wf
