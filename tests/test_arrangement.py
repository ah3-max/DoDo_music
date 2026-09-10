"""P4：plan_arrangement / plan_two_pieces 純函式測試（FR-055/FR-057/D-024）。"""
from orchestrator.services.arrangement import plan_arrangement, plan_two_pieces

_SEG = {"intro": 10, "main": 30, "variation": 20, "extension": 20,
        "contrast": 15, "outro": 10}


def _counts(seq):
    from collections import Counter
    return Counter(seq)


def test_intro_outro_at_ends_and_total_ge_target():
    seq = plan_arrangement(300, _SEG)
    assert seq[0] == "intro"
    assert seq[-1] == "outro"
    total = sum(_SEG[s] for s in seq)
    assert total >= 300


def test_non_main_reuse_capped_main_unlimited():
    seq = plan_arrangement(1200, _SEG, max_reuse=4)
    c = _counts(seq)
    for name in ("variation", "extension", "contrast"):
        assert c[name] <= 4                      # 非主體 ≤ max_reuse (FR-057)
    assert c["main"] > 4                          # 主體不限 (D-024)


def test_return_every_bounds_consecutive_non_main():
    seq = plan_arrangement(1200, _SEG, return_every=3)
    # 去掉首尾 intro/outro 後，任兩個 main 之間非主體 ≤ return_every-1
    mids = [s for s in seq if s != "intro" and s != "outro"]
    run = 0
    for s in mids:
        if s == "main":
            run = 0
        else:
            run += 1
            assert run <= 3 - 1


def test_no_intro_outro_when_absent():
    seg = {"main": 30, "variation": 20}
    seq = plan_arrangement(100, seg)
    assert "intro" not in seq and "outro" not in seq
    assert seq[0] == "main"


def test_two_pieces_each_half_and_different_order():
    pieces = plan_two_pieces(7200, _SEG)
    assert len(pieces) == 2
    for p in pieces:
        assert sum(_SEG[s] for s in p) >= 3600
    assert pieces[0] != pieces[1]                 # 段序不同


def test_empty_when_no_main():
    assert plan_arrangement(300, {"intro": 10, "outro": 10}) == []
