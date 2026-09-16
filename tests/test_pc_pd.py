"""P-C/P-D（2026-09-15）後端可測部分：
  G-13 get_assets 回 meta；G-12 評審 prompt 帶入可調門檻 img_pass_score。
（P-C 純前端六項以 CDP 截圖驗收，見 docs/assets。）
"""
from types import SimpleNamespace

import pytest

from orchestrator.api import jobs as J
from orchestrator.services import video as V


class _ExecResult:
    def __init__(self, many=None):
        self._many = many or []

    def scalars(self):
        return SimpleNamespace(all=lambda: self._many)


class _FakeDB:
    def __init__(self, results):
        self._r = list(results)

    async def execute(self, *a, **k):
        return self._r.pop(0) if self._r else _ExecResult()


# ── G-13：get_assets 回 meta（縮圖角標分數/角色）──────────────────────────

@pytest.mark.asyncio
async def test_get_assets_includes_meta(monkeypatch):
    async def _job404(jid, db):
        return SimpleNamespace(id="J-1")
    monkeypatch.setattr(J, "_get_job_or_404", _job404)

    a = SimpleNamespace(id="a1", type="image", variant_index=0, path="/x.png",
                        is_winner=True, is_rejected=False, status="selected",
                        meta={"score": 8.5, "role": "candidate"})
    r = await J.get_assets("J-1", _FakeDB([_ExecResult(many=[a])]))
    row = r["data"][0]
    assert row["meta"] == {"score": 8.5, "role": "candidate"}


@pytest.mark.asyncio
async def test_get_assets_meta_defaults_empty(monkeypatch):
    async def _job404(jid, db):
        return SimpleNamespace(id="J-1")
    monkeypatch.setattr(J, "_get_job_or_404", _job404)

    a = SimpleNamespace(id="a1", type="music", variant_index=0, path="/x.wav",
                        is_winner=False, is_rejected=False, status="candidate", meta=None)
    r = await J.get_assets("J-1", _FakeDB([_ExecResult(many=[a])]))
    assert r["data"][0]["meta"] == {}


# ── G-12：評審 prompt 帶入可調門檻（不再寫死 6）────────────────────────────

@pytest.mark.asyncio
async def test_review_prompt_uses_configured_threshold(monkeypatch):
    captured = {}

    class _FakeLLM:
        async def chat(self, role, messages, *, db=None, images=None):
            captured["messages"] = messages
            return '{"scores": [{"index": 0, "total": 9}], "winner_index": 0}'

    monkeypatch.setattr(V, "get_llm_client", lambda: _FakeLLM())
    dna = SimpleNamespace(visual_style={"a": 1})
    out = await V._llm_review_batch(dna, ["/p0.png"], db=None, img_pass_score=7.5)

    content = captured["messages"][0]["content"]
    assert "< 7.5" in content            # 門檻進 prompt，隨設定變
    assert "< 6" not in content          # 不再寫死 6
    assert out["batch_ok"] is True       # 9 ≥ 7.5


@pytest.mark.asyncio
async def test_review_batch_not_ok_below_threshold(monkeypatch):
    class _FakeLLM:
        async def chat(self, role, messages, *, db=None, images=None):
            return '{"scores": [{"index": 0, "total": 5}], "winner_index": 0}'

    monkeypatch.setattr(V, "get_llm_client", lambda: _FakeLLM())
    dna = SimpleNamespace(visual_style={})
    out = await V._llm_review_batch(dna, ["/p0.png"], db=None, img_pass_score=7.5)
    assert out["batch_ok"] is False      # 5 < 7.5 → 不放行
