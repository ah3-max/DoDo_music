"""
LLM client — 角色→供應商→模型路由，OpenAI 相容介面。

規格：S-004 / D-004 / D-006
- 依「角色」查登錄表取供應商 + 模型；system prompt 從 prompts/{role}.md 載入。
- 支援本地（LM Studio）與線上（OpenAI 相容）供應商；線上需帶 API 金鑰。
- 評審角色支援帶入圖片（base64 / 路徑）。
- 線上失敗可退回本地模型（可設）。
- 音樂生成不走此 client（音樂是 ComfyUI，C-001）。
"""
import base64
import logging
import os
from typing import Any, Dict, List, Optional

import httpx
from tenacity import (
    retry, retry_if_exception_type, stop_after_attempt, wait_exponential,
)

logger = logging.getLogger(__name__)

PROMPTS_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "prompts")

# 角色名稱 → prompt 檔名
ROLE_PROMPT_MAP = {
    "趨勢分析師": "trend_analyst.md",
    "製作人": "producer.md",
    "評審": "reviewer.md",
    "提示詞工程師": "prompt_engineer.md",
    "文案": "copywriter.md",
}


class LLMError(Exception):
    pass


class LLMClient:
    def __init__(self, fallback_to_local: bool = True):
        self._fallback_to_local = fallback_to_local
        self._system_prompt_cache: Dict[str, str] = {}

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def chat(
        self,
        role: str,
        messages: List[Dict[str, Any]],
        *,
        db=None,
        images: Optional[List[str]] = None,  # 圖片路徑清單（供評審角色）
        temperature: float = 0.7,
        max_tokens: int = 2048,
    ) -> str:
        """
        依角色名稱呼叫 LLM，回傳 assistant 回覆文字。

        db: AsyncSession — 用於查角色登錄表。若為 None，退回使用環境變數端點。
        images: 圖片路徑，角色支援多模態時才有效（評審）。
        """
        provider_info = await self._resolve_role(role, db)
        system_prompt = self._load_system_prompt(role)

        full_messages = [{"role": "system", "content": system_prompt}]
        full_messages.extend(messages)

        if images:
            full_messages = self._inject_images(full_messages, images)

        try:
            return await self._call(provider_info, full_messages, temperature, max_tokens)
        except LLMError as e:
            if self._fallback_to_local and provider_info.get("api_key"):
                logger.warning("Online LLM failed (%s), falling back to local", e)
                local_info = await self._local_fallback(db)
                if local_info:
                    return await self._call(local_info, full_messages, temperature, max_tokens)
            raise

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    async def _resolve_role(self, role: str, db) -> Dict[str, Any]:
        """角色→供應商→模型：一律走 routing.resolve_role（單一真相，D-005/D-006）；
        查無/無 db 才退回環境變數預設值。"""
        if db is not None:
            from orchestrator.routing import RoutingError, resolve_role
            try:
                return await resolve_role(role, db)
            except RoutingError:
                logger.warning("角色 %s 不在登錄表，改用環境變數預設", role)
            except Exception as e:
                logger.warning("DB 角色查詢失敗 (%s)，改用環境變數預設", e)

        # 退回環境變數
        from orchestrator.config import settings
        return {
            "endpoint": settings.lmstudio_endpoint,
            "api_key": None,
            "model": "default",
        }

    async def _local_fallback(self, db) -> Optional[Dict[str, Any]]:
        """線上失敗時找本地（無金鑰）供應商退回（D-006）：走 routing；查無則退環境變數。"""
        if db is not None:
            from orchestrator.routing import resolve_local_provider
            try:
                info = await resolve_local_provider(db)
                if info:
                    return info
            except Exception as e:
                logger.warning("本地供應商查詢失敗 (%s)，改用環境變數預設", e)

        from orchestrator.config import settings
        return {"endpoint": settings.lmstudio_endpoint, "api_key": None, "model": "default"}

    def _load_system_prompt(self, role: str) -> str:
        if role in self._system_prompt_cache:
            return self._system_prompt_cache[role]

        filename = ROLE_PROMPT_MAP.get(role)
        if filename:
            path = os.path.join(PROMPTS_DIR, filename)
            if os.path.exists(path):
                with open(path, encoding="utf-8") as f:
                    prompt = f.read()
                self._system_prompt_cache[role] = prompt
                return prompt

        logger.warning("System prompt not found for role: %s", role)
        return f"You are {role}."

    @retry(
        retry=retry_if_exception_type((httpx.HTTPError, LLMError)),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        reraise=True,
    )
    async def _call(
        self,
        provider_info: Dict[str, Any],
        messages: List[Dict],
        temperature: float,
        max_tokens: int,
    ) -> str:
        endpoint = provider_info["endpoint"].rstrip("/")
        model = provider_info["model"]
        api_key = provider_info.get("api_key")

        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }

        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.post(
                f"{endpoint}/v1/chat/completions",
                json=payload,
                headers=headers,
            )

        if resp.status_code != 200:
            raise LLMError(
                f"LLM API error {resp.status_code}: {resp.text[:300]}"
            )

        data = resp.json()
        content = data["choices"][0]["message"]["content"]
        return content

    def _inject_images(
        self, messages: List[Dict], image_paths: List[str]
    ) -> List[Dict]:
        """將圖片以 base64 注入最後一則 user message 的 content。"""
        result = list(messages)
        last_user_idx = next(
            (i for i in reversed(range(len(result))) if result[i]["role"] == "user"),
            None,
        )
        if last_user_idx is None:
            return result

        original = result[last_user_idx]["content"]
        content_parts: List[Dict] = [{"type": "text", "text": original}]

        for path in image_paths:
            if not os.path.exists(path):
                logger.warning("Image not found: %s", path)
                continue
            with open(path, "rb") as f:
                b64 = base64.b64encode(f.read()).decode()
            ext = os.path.splitext(path)[1].lstrip(".")
            mime = f"image/{ext}" if ext in ("jpg", "jpeg", "png", "webp") else "image/jpeg"
            content_parts.append({
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{b64}"},
            })

        result[last_user_idx] = {**result[last_user_idx], "content": content_parts}
        return result


_default_llm_client: Optional[LLMClient] = None


def get_llm_client() -> LLMClient:
    global _default_llm_client
    if _default_llm_client is None:
        _default_llm_client = LLMClient()
    return _default_llm_client
