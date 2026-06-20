"""
comfy client 節點查詢／健檢單元測（Part 2 節點與模型管理 / FR-072 / D-A）。

涵蓋 orchestrator/clients/comfy.py 的新增能力：
  - _parse_models：純函式，餵假 object_info → 依 loader 分組、只收 *_name combo、
    濾掉非 loader 類別與非模型 combo（weight_dtype）、缺欄不拋、空輸入回 {}。
  - ping：mock httpx → 回往返秒數（float≥0）；非 200 / 連線逾時拋 ComfyError。
純解析不需 DB / 網路；ping 用 monkeypatch 假 httpx client（不打真網路）。
"""
import httpx
import pytest

from orchestrator.clients import comfy as C
from orchestrator.clients.comfy import ComfyClient, ComfyError


# ── _parse_models（純函式，mock object_info）─────────────────────────────────

def test_parse_models_groups_by_loader_and_takes_name_combos():
    object_info = {
        "CheckpointLoaderSimple": {
            "input": {"required": {"ckpt_name": [["a.safetensors", "b.ckpt"], {}]}}
        },
        "VAELoader": {"input": {"required": {"vae_name": [["v.pt"], {}]}}},
    }
    models = ComfyClient._parse_models(object_info)
    assert models["CheckpointLoaderSimple"] == ["a.safetensors", "b.ckpt"]
    assert models["VAELoader"] == ["v.pt"]


def test_parse_models_ignores_non_loader_classes():
    """非 loader 類別即使有 *_name combo（如 KSampler.sampler_name）也不收。"""
    object_info = {
        "KSampler": {"input": {"required": {"sampler_name": [["euler", "dpmpp_2m"], {}]}}},
    }
    assert ComfyClient._parse_models(object_info) == {}


def test_parse_models_skips_non_name_combos():
    """loader 內非 *_name 的 combo（如 UNETLoader.weight_dtype）不混入模型清單。"""
    object_info = {
        "UNETLoader": {
            "input": {"required": {
                "unet_name": [["u.gguf"], {}],
                "weight_dtype": [["fp8_e4m3fn", "default"], {}],
            }}
        },
    }
    models = ComfyClient._parse_models(object_info)
    assert models["UNETLoader"] == ["u.gguf"]
    assert "fp8_e4m3fn" not in models["UNETLoader"]


def test_parse_models_tolerates_missing_fields_and_empty():
    assert ComfyClient._parse_models({}) == {}
    assert ComfyClient._parse_models(None) == {}
    # loader 類別但 required 缺檔清單型輸入 → 不出現在結果
    assert ComfyClient._parse_models(
        {"VAELoader": {"input": {"required": {"foo": ["INT", {}]}}}}
    ) == {}


# ── ping（mock httpx；不打真網路）────────────────────────────────────────────

class _FakeResp:
    def __init__(self, status_code):
        self.status_code = status_code
        self.text = ""


class _FakeAsyncClient:
    """模擬 httpx.AsyncClient 作 async context manager；可設回應或拋例外。"""

    def __init__(self, *, status_code=None, raise_exc=None):
        self._status_code = status_code
        self._raise_exc = raise_exc

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, **kw):
        if self._raise_exc is not None:
            raise self._raise_exc
        return _FakeResp(self._status_code)


@pytest.mark.asyncio
async def test_ping_returns_latency_on_200(monkeypatch):
    monkeypatch.setattr(
        C.httpx, "AsyncClient", lambda *a, **k: _FakeAsyncClient(status_code=200)
    )
    latency = await ComfyClient().ping("http://node:8188")
    assert isinstance(latency, float) and latency >= 0.0


@pytest.mark.asyncio
async def test_ping_raises_on_non_200(monkeypatch):
    monkeypatch.setattr(
        C.httpx, "AsyncClient", lambda *a, **k: _FakeAsyncClient(status_code=500)
    )
    with pytest.raises(ComfyError):
        await ComfyClient().ping("http://node:8188")


@pytest.mark.asyncio
async def test_ping_raises_on_timeout(monkeypatch):
    monkeypatch.setattr(
        C.httpx, "AsyncClient",
        lambda *a, **k: _FakeAsyncClient(raise_exc=httpx.ConnectTimeout("timeout")),
    )
    with pytest.raises(ComfyError):
        await ComfyClient().ping("http://node:8188")
