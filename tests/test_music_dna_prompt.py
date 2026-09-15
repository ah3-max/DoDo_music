"""H-6（2026-09-14）：_music_dna_to_prompt / _flatten_dna_value 防炸。

LLM 回 instrumentation 為 dict 陣列（[{"instrument":..,"role":..}]）時，
原本 ", ".join 直接炸（J-0017）；攤平後任意結構都不應丟例外。
"""
from orchestrator.services.music import _flatten_dna_value, _music_dna_to_prompt


def test_flatten_dict_picks_instrument_key():
    assert _flatten_dna_value({"instrument": "Warm Electric Piano", "role": "lead"}) \
        == "Warm Electric Piano"


def test_flatten_list_of_dicts():
    v = _flatten_dna_value([
        {"instrument": "Warm Electric Piano", "role": "lead"},
        {"instrument": "Soft Pad", "role": "backing"},
    ])
    assert "Warm Electric Piano" in v and "Soft Pad" in v


def test_flatten_str_and_scalars():
    assert _flatten_dna_value("piano") == "piano"
    assert _flatten_dna_value(72) == "72"


def test_prompt_with_dict_array_instrumentation():
    dna = {"instrumentation": [{"instrument": "Warm Electric Piano", "role": "lead"}],
           "mood": "relaxing", "key": "C major", "tempo_bpm": 72}
    p = _music_dna_to_prompt(dna)
    assert "Warm Electric Piano" in p
    assert "relaxing" in p
    assert "C major key" in p
    assert "72 BPM" in p


def test_prompt_mixed_shapes_never_raises():
    # dict / list / str / 巢狀混合都不應丟例外
    dna = {"mood": {"name": "calm"}, "instrumentation": ["piano", {"instrument": "cello"}],
           "key": {"value": "A minor"}, "tempo_bpm": [60, 70]}
    p = _music_dna_to_prompt(dna)
    assert isinstance(p, str) and p


def test_prompt_empty_falls_back():
    assert _music_dna_to_prompt({}) == "relaxing background music"
