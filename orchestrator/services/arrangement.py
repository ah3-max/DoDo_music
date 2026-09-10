"""
S-023 音樂編排計畫（純函式，FR-055 回錨點 / FR-057 重用上限 / D-024 主體不限）。

plan_arrangement：給定各段時長，排出「主體↔非主體交錯、定期回錨、非主體有重用上限」
的段名序列；長度 ≥ target（實際由 ffmpeg -t 截斷）。歌間硬切（D-011），此處只排序。

plan_two_pieces：> 2 小時拆兩首各半，同素材、段序不同（第二首非主體輪轉順序對調）。

純函式、不碰 IO，便於單元測。
"""
from typing import Dict, List, Optional

# 非主體段候選（輪轉池順序；plan_two_pieces 第二首會對調 variation/extension）
_DEFAULT_POOL_ORDER = ("variation", "extension", "contrast")


def plan_arrangement(
    target_secs: float,
    segments: Dict[str, float],
    main: str = "main",
    max_reuse: int = 4,
    return_every: int = 3,
    pool_order: Optional[tuple] = None,
) -> List[str]:
    """排出段名序列。

    規則：
      - intro（若存在）固定開頭、outro（若存在）固定結尾。
      - 中段：每放 1 個主體，接最多 `return_every-1` 個非主體（保證定期回錨，FR-055）。
      - 非主體從 `pool_order` 輪轉；某段用滿 `max_reuse` 即退出輪轉（FR-057）；池空後全用主體補滿。
      - 主體不受重用上限（D-024）。
      - 序列總長 ≥ target（含 outro）。
    main 不存在或時長 0 → 回空序列（呼叫端需處理）。
    """
    def dur(name: str) -> float:
        return float(segments.get(name, 0.0) or 0.0)

    if dur(main) <= 0:
        return []

    order = pool_order or _DEFAULT_POOL_ORDER
    pool = [n for n in order if dur(n) > 0]
    reuse = {n: 0 for n in pool}
    rot = 0

    has_intro = dur("intro") > 0
    outro_dur = dur("outro")

    seq: List[str] = []
    total = 0.0
    if has_intro:
        seq.append("intro")
        total += dur("intro")

    def _next_non_main():
        nonlocal rot
        avail = [n for n in pool if reuse[n] < max_reuse]
        if not avail:
            return None
        name = avail[rot % len(avail)]
        rot += 1
        return name

    # 主體↔非主體交錯，直到（含 outro）達 target
    while total + outro_dur < target_secs:
        seq.append(main)
        total += dur(main)
        if total + outro_dur >= target_secs:
            break
        for _ in range(max(0, return_every - 1)):
            if total + outro_dur >= target_secs:
                break
            name = _next_non_main()
            if name is None:
                break
            seq.append(name)
            reuse[name] += 1
            total += dur(name)

    if outro_dur > 0:
        seq.append("outro")
        total += outro_dur

    return seq


def plan_two_pieces(
    target_secs: float,
    segments: Dict[str, float],
    main: str = "main",
    max_reuse: int = 4,
    return_every: int = 3,
) -> List[List[str]]:
    """> 2 小時：拆兩首各半，同 key/bpm 素材、段序不同（第二首非主體輪轉對調）。"""
    half = target_secs / 2.0
    piece1 = plan_arrangement(half, segments, main, max_reuse, return_every,
                              pool_order=_DEFAULT_POOL_ORDER)
    swapped = ("extension", "variation", "contrast")
    piece2 = plan_arrangement(half, segments, main, max_reuse, return_every,
                              pool_order=swapped)
    return [piece1, piece2]
