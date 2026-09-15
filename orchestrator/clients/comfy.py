"""
ComfyUI client — submit workflow, poll progress, fetch output.

規格：S-003 / D-005 / D-030
換模型 = 換 workflow JSON；換機器 = 換 endpoint；client 不寫死任何模型名。
遠端產物一律走 HTTP /view 取回，不假設本機路徑（D-030）。
"""
import asyncio
import copy
import json
import logging
import os
import time
import uuid
from typing import Any, Dict, List, Optional

import httpx
import websockets
from tenacity import (
    retry, retry_if_exception_type, stop_after_attempt, wait_exponential,
)

logger = logging.getLogger(__name__)


class ComfyError(Exception):
    pass


# object_info 中「會列出已安裝模型檔」的 loader 節點類別（Part 2 節點模型下拉）。
# 各 loader 的 input.required.<param> 的 spec[0] 為可用檔清單（combo 選項）。
_LOADER_CLASSES = (
    "CheckpointLoaderSimple", "CheckpointLoader", "UNETLoader", "VAELoader",
    "CLIPLoader", "DualCLIPLoader", "LoraLoader", "ControlNetLoader",
    "UpscaleModelLoader", "DiffusersLoader", "unCLIPCheckpointLoader",
)


class ComfyClient:
    def __init__(self, max_retries: int = 3, poll_interval: float = 2.0,
                 timeout: float = 600.0):
        self._max_retries = max_retries
        self._poll_interval = poll_interval
        self._timeout = timeout
        self._client_id = str(uuid.uuid4())

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def upload_image(self, endpoint: str, file_path: str) -> str:
        """
        上傳圖片到 ComfyUI /upload/image。
        回傳 filename（可在 workflow LoadImage 節點的 inputs.image 引用）。
        """
        filename = os.path.basename(file_path)
        with open(file_path, "rb") as f:
            content = f.read()

        ext = os.path.splitext(filename)[1].lower()
        mime = {".png": "image/png", ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg", ".webp": "image/webp"}.get(ext, "image/png")

        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                f"{endpoint}/upload/image",
                files={"image": (filename, content, mime)},
            )
        if resp.status_code != 200:
            raise ComfyError(f"upload_image failed: {resp.status_code} {resp.text[:200]}")
        data = resp.json()
        return data.get("name", filename)

    async def submit(
        self,
        endpoint: str,
        workflow_json: Dict[str, Any],
        prompt_overrides: Optional[Dict[str, Any]] = None,
        randomize_missing_seed: bool = True,
    ) -> str:
        """
        workflow_json 為 ComfyUI API 格式 JSON。
        prompt_overrides 格式：{ "node_id": { "inputs": { "field": value } } }
        randomize_missing_seed：只對「overrides 未明確指定 seed 的節點欄位」補亂數
          seed（破 ComfyUI 快取）；呼叫端已指定的 seed 一律照用，不覆蓋。
        回傳 prompt_id。
        """
        overrides = prompt_overrides or {}
        workflow = self._apply_overrides(workflow_json, overrides)
        if randomize_missing_seed:
            workflow = self._randomize_seeds(workflow, overrides)
        return await self._submit_with_retry(endpoint, workflow)

    @staticmethod
    def _randomize_seeds(
        workflow: Dict[str, Any],
        overrides: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """只補「overrides 未明確指定」的 seed —— 否則 ComfyUI 認定 workflow 沒變,直接回快取。

        2026-09-14 實測(J-0016 音樂階段空轉 25 分鐘):
          ComfyUI log 第一次 `Prompt executed in 17.21 seconds`(真的生成),
          之後每一次都 `Prompt executed in 0.00 seconds` → 回同一個
          s000_ace_00012.mp3。GPU 使用率 0%、queue 空,但編排器以為還在跑。
        連帶讓 WebSocket 也失效:prompt 0 秒就「完成」,完成訊息在 ws 連上前就發完了,
        `_ws_wait` 等滿 self._timeout(600s)才 fallback polling → 每輪白等 10 分鐘。

        H-2（2026-09-14 正規化）：原本無條件蓋所有 seed，會把呼叫端（比測台
        FR-100 同條件比對、P2 regenerate 存進 meta.seed 供重現）明確指定的 seed
        一併蓋掉 → meta 不可信、比測台失準。改為「呼叫端有給就照用，只補沒給的」。
        呼叫端要每次變（音樂候選/功能段/家族）就自己塞亂數 seed 進 overrides（見
        services/music._seed_overrides），meta 記的即實際送出的值。
        """
        import random
        ov = overrides or {}
        for node_id, node in workflow.items():
            if not isinstance(node, dict):
                continue
            inputs = node.get("inputs")
            if not isinstance(inputs, dict):
                continue
            ov_fields = (ov.get(node_id) or {}).get("inputs", {})
            for key, val in list(inputs.items()):
                # 只動純數值的 seed 欄位;連到其他節點的(list 形式)不能碰;
                # overrides 已指定該節點該欄位 → 尊重呼叫端,不覆蓋。
                if key.lower() in ("seed", "noise_seed") and isinstance(val, (int, float)) \
                        and key not in ov_fields:
                    inputs[key] = random.randint(0, 2 ** 31 - 1)
        return workflow

    async def wait_for_completion(
        self,
        endpoint: str,
        prompt_id: str,
        use_websocket: bool = True,
    ) -> Dict[str, Any]:
        """
        等待生成完成，回傳 history entry（含 outputs）。
        優先嘗試 WebSocket；失敗則退到輪詢。
        """
        if use_websocket:
            try:
                return await asyncio.wait_for(
                    self._ws_wait(endpoint, prompt_id),
                    timeout=self._timeout,
                )
            except Exception as e:
                logger.warning("WebSocket wait failed (%s), falling back to polling", e)

        return await self._poll_until_done(endpoint, prompt_id)

    async def fetch_output(
        self,
        endpoint: str,
        filename: str,
        dest_path: str,
        subfolder: str = "",
        file_type: str = "output",
    ) -> str:
        """
        從 ComfyUI GET /view 下載產物並儲存到 dest_path。
        回傳 dest_path。
        """
        params = {"filename": filename, "type": file_type}
        if subfolder:
            params["subfolder"] = subfolder

        os.makedirs(os.path.dirname(dest_path), exist_ok=True)

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            async with client.stream("GET", f"{endpoint}/view", params=params) as resp:
                if resp.status_code != 200:
                    raise ComfyError(
                        f"fetch_output failed: {resp.status_code} {filename}"
                    )
                with open(dest_path, "wb") as f:
                    async for chunk in resp.aiter_bytes(chunk_size=65536):
                        f.write(chunk)

        logger.info("Fetched %s → %s", filename, dest_path)
        return dest_path

    async def submit_and_fetch(
        self,
        endpoint: str,
        workflow_json: Dict[str, Any],
        prompt_overrides: Optional[Dict[str, Any]],
        dest_dir: str,
    ) -> list[str]:
        """
        提交 workflow、等待完成、取回所有輸出檔。
        回傳儲存後的本地檔案路徑清單。
        """
        prompt_id = await self.submit(endpoint, workflow_json, prompt_overrides)
        history = await self.wait_for_completion(endpoint, prompt_id)
        return await self._download_outputs(endpoint, history, prompt_id, dest_dir)

    # ------------------------------------------------------------------
    # 節點查詢／健檢（Part 2 節點與模型管理）
    # ------------------------------------------------------------------

    async def get_object_info(self, endpoint: str, timeout: float = 10.0) -> Dict[str, Any]:
        """GET /object_info — ComfyUI 原生節點/模型清單原始回應。"""
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(f"{endpoint}/object_info")
        if resp.status_code != 200:
            raise ComfyError(
                f"GET /object_info failed: {resp.status_code} {resp.text[:200]}"
            )
        return resp.json()

    async def list_models(self, endpoint: str) -> Dict[str, List[str]]:
        """拉該節點 object_info → 整理成 {loader 類別: [可用模型檔...]}（供下拉選用）。"""
        return self._parse_models(await self.get_object_info(endpoint))

    async def ping(self, endpoint: str, timeout: float = 5.0) -> float:
        """打 ComfyUI 輕量端點（/system_stats）量往返秒數；非 200 或逾時拋 ComfyError。"""
        start = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.get(f"{endpoint}/system_stats")
        except httpx.HTTPError as e:
            raise ComfyError(f"ping {endpoint} failed: {e}") from e
        if resp.status_code != 200:
            raise ComfyError(f"ping {endpoint}: HTTP {resp.status_code}")
        return time.perf_counter() - start

    async def system_stats(self, endpoint: str, timeout: float = 5.0) -> Dict[str, Any]:
        """GET /system_stats — 節點系統資訊（含 devices/VRAM；Part 3 節點 GPU 監控）。"""
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(f"{endpoint}/system_stats")
        if resp.status_code != 200:
            raise ComfyError(f"GET /system_stats failed: {resp.status_code}")
        return resp.json()

    @staticmethod
    def _parse_models(object_info: Dict[str, Any]) -> Dict[str, List[str]]:
        """從 object_info 解析各 loader 的可用模型檔清單。

        ComfyUI object_info 以節點類別為 key；combo 輸入的 spec 形如
        `[[<選項...>], {meta}]`，spec[0] 即可用檔清單。只取已知 loader 類別
        （_LOADER_CLASSES），且只收參數名以 `_name` 結尾者（ckpt_name/unet_name/
        vae_name/clip_name…）——避開 weight_dtype 等非模型 combo。純函式、不做 IO，
        供單元測試直接餵假 object_info。
        """
        result: Dict[str, List[str]] = {}
        for cls, spec in (object_info or {}).items():
            if cls not in _LOADER_CLASSES:
                continue
            required = ((spec or {}).get("input", {}) or {}).get("required", {}) or {}
            files: List[str] = []
            for pname, pspec in required.items():
                if not pname.endswith("_name"):
                    continue
                if (isinstance(pspec, list) and pspec
                        and isinstance(pspec[0], list)):
                    files.extend(o for o in pspec[0] if isinstance(o, str))
            if files:
                result[cls] = files
        return result

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @retry(
        retry=retry_if_exception_type((httpx.HTTPError, ComfyError)),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        reraise=True,
    )
    async def _submit_with_retry(self, endpoint: str, workflow: Dict) -> str:
        payload = {"prompt": workflow, "client_id": self._client_id}
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(f"{endpoint}/prompt", json=payload)
            if resp.status_code != 200:
                raise ComfyError(f"POST /prompt failed: {resp.status_code} {resp.text[:200]}")
            data = resp.json()
            prompt_id = data.get("prompt_id")
            if not prompt_id:
                raise ComfyError(f"No prompt_id in response: {data}")
            logger.info("Submitted prompt %s to %s", prompt_id, endpoint)
            return prompt_id

    async def _ws_wait(self, endpoint: str, prompt_id: str) -> Dict:
        ws_url = endpoint.replace("http://", "ws://").replace("https://", "wss://")
        ws_url = f"{ws_url}/ws?clientId={self._client_id}"

        async with websockets.connect(ws_url) as ws:
            while True:
                raw = await asyncio.wait_for(ws.recv(), timeout=self._timeout)
                msg = json.loads(raw) if isinstance(raw, str) else {}
                mtype = msg.get("type", "")
                data = msg.get("data", {})

                if mtype == "executing" and data.get("node") is None:
                    if data.get("prompt_id") == prompt_id:
                        # 完成
                        return await self._get_history(endpoint, prompt_id)

                if mtype == "execution_error":
                    if data.get("prompt_id") == prompt_id:
                        raise ComfyError(f"ComfyUI execution error: {data}")

    async def _poll_until_done(self, endpoint: str, prompt_id: str) -> Dict:
        async with httpx.AsyncClient(timeout=30.0) as client:
            deadline = asyncio.get_event_loop().time() + self._timeout
            while asyncio.get_event_loop().time() < deadline:
                resp = await client.get(f"{endpoint}/history/{prompt_id}")
                if resp.status_code == 200:
                    data = resp.json()
                    if prompt_id in data:
                        entry = data[prompt_id]
                        if entry.get("status", {}).get("completed"):
                            return entry
                        if entry.get("status", {}).get("status_str") == "error":
                            raise ComfyError(f"ComfyUI job errored: {entry}")
                await asyncio.sleep(self._poll_interval)
            raise ComfyError(f"Timeout waiting for prompt {prompt_id}")

    async def _get_history(self, endpoint: str, prompt_id: str) -> Dict:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(f"{endpoint}/history/{prompt_id}")
            if resp.status_code != 200:
                raise ComfyError(f"GET /history failed: {resp.status_code}")
            data = resp.json()
            return data.get(prompt_id, {})

    async def _download_outputs(
        self, endpoint: str, history: Dict, prompt_id: str, dest_dir: str
    ) -> list[str]:
        outputs = history.get("outputs", {})
        saved: list[str] = []
        for node_id, node_out in outputs.items():
            for media_key in ("images", "videos", "audio", "gifs"):
                for item in node_out.get(media_key, []):
                    filename = item["filename"]
                    subfolder = item.get("subfolder", "")
                    dest_path = os.path.join(dest_dir, filename)
                    await self.fetch_output(
                        endpoint, filename, dest_path, subfolder=subfolder
                    )
                    saved.append(dest_path)
        return saved

    @staticmethod
    def _apply_overrides(
        workflow: Dict[str, Any],
        overrides: Dict[str, Any],
    ) -> Dict[str, Any]:
        result = copy.deepcopy(workflow)
        for node_id, patch in overrides.items():
            if node_id not in result:
                logger.warning("Override node_id %s not in workflow", node_id)
                continue
            for key, val in patch.get("inputs", {}).items():
                result[node_id].setdefault("inputs", {})[key] = val
        return result


# 模組層級單例（可被 override 用於測試）
_default_client: Optional[ComfyClient] = None


def get_comfy_client() -> ComfyClient:
    global _default_client
    if _default_client is None:
        _default_client = ComfyClient()
    return _default_client
