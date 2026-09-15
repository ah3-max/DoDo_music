"""H-3（2026-09-14）：LM Studio 純文字關思考（reasoning_effort:none）。

- 純文字 + LM Studio + 開關開 → payload 含 reasoning_effort:none。
- 帶圖（vision）→ 不含（關思考會回空字串，J-0014）。
- 開關關（llm_options.disable_reasoning_for_text=False）→ 不含。
- 非 LM Studio 供應商 → 不含（改讀 provider name，不再猜 :1234）。
"""
import pytest

from orchestrator.clients import llm as llm_mod
from orchestrator.clients.llm import LLMClient


class _FakeResp:
    status_code = 200

    def json(self):
        return {"choices": [{"message": {"content": "ok"}}]}


class _FakeClient:
    captured: dict = {}

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, json=None, headers=None):
        _FakeClient.captured = json
        return _FakeResp()


@pytest.fixture(autouse=True)
def _patch_httpx(monkeypatch):
    _FakeClient.captured = {}
    monkeypatch.setattr(llm_mod.httpx, "AsyncClient", _FakeClient)


_LMSTUDIO = {"endpoint": "http://192.168.1.216:1234", "api_key": None,
             "model": "qwen3", "name": "lmstudio-r770"}
_ONLINE = {"endpoint": "https://api.openai.com", "api_key": "sk-x",
           "model": "gpt", "name": "openai-main"}
_TEXT = [{"role": "user", "content": "give me json"}]
_WITH_IMAGE = [{"role": "user", "content": [
    {"type": "text", "text": "rate this"},
    {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}},
]}]


@pytest.mark.asyncio
async def test_text_lmstudio_disables_reasoning():
    c = LLMClient()
    await c._call(_LMSTUDIO, _TEXT, 0.7, 2048, disable_reasoning=True)
    assert _FakeClient.captured.get("reasoning_effort") == "none"


@pytest.mark.asyncio
async def test_image_keeps_reasoning():
    c = LLMClient()
    await c._call(_LMSTUDIO, _WITH_IMAGE, 0.7, 2048, disable_reasoning=True)
    assert "reasoning_effort" not in _FakeClient.captured


@pytest.mark.asyncio
async def test_toggle_off_keeps_reasoning():
    c = LLMClient()
    await c._call(_LMSTUDIO, _TEXT, 0.7, 2048, disable_reasoning=False)
    assert "reasoning_effort" not in _FakeClient.captured


@pytest.mark.asyncio
async def test_non_lmstudio_keeps_reasoning():
    c = LLMClient()
    await c._call(_ONLINE, _TEXT, 0.7, 2048, disable_reasoning=True)
    assert "reasoning_effort" not in _FakeClient.captured


# ── _reasoning_disabled 讀 system_kv ─────────────────────────────────────

@pytest.mark.asyncio
async def test_reasoning_disabled_defaults_true_without_db():
    assert await LLMClient._reasoning_disabled(None) is True


@pytest.mark.asyncio
async def test_reasoning_disabled_reads_kv(monkeypatch):
    async def _fake_get_json(db, key, default=None):
        return {"disable_reasoning_for_text": False}

    monkeypatch.setattr("orchestrator.system_kv.get_json", _fake_get_json)
    assert await LLMClient._reasoning_disabled(object()) is False


@pytest.mark.asyncio
async def test_reasoning_disabled_true_when_kv_empty(monkeypatch):
    async def _fake_get_json(db, key, default=None):
        return {}

    monkeypatch.setattr("orchestrator.system_kv.get_json", _fake_get_json)
    assert await LLMClient._reasoning_disabled(object()) is True
