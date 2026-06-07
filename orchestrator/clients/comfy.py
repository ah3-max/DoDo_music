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
import uuid
from typing import Any, Dict, Optional

import httpx
import websockets
from tenacity import (
    retry, retry_if_exception_type, stop_after_attempt, wait_exponential,
)

logger = logging.getLogger(__name__)


class ComfyError(Exception):
    pass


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
    ) -> str:
        """
        workflow_json 為 ComfyUI API 格式 JSON。
        prompt_overrides 格式：{ "node_id": { "inputs": { "field": value } } }
        回傳 prompt_id。
        """
        workflow = self._apply_overrides(workflow_json, prompt_overrides or {})
        return await self._submit_with_retry(endpoint, workflow)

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
