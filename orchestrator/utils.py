"""
共用小工具（各 service 共用，避免重複）。
"""
import asyncio
import json
import logging
from typing import Any

logger = logging.getLogger(__name__)


def parse_llm_json(text: str, *, fallback: Any = None) -> Any:
    """
    從 LLM 回應萃取 JSON。
    容忍 markdown code block 包裹（```json ... ```），
    容忍前後有說明文字（找第一個 { ... } 區塊）。
    解析失敗回傳 fallback。
    """
    t = text.strip()

    # 去掉 markdown code block 標記
    if t.startswith("```"):
        lines = [l for l in t.splitlines() if not l.startswith("```")]
        t = "\n".join(lines).strip()

    # 直接嘗試
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        pass

    # 找第一個完整 {...} 區塊
    start = t.find("{")
    end = t.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(t[start : end + 1])
        except json.JSONDecodeError:
            pass

    logger.warning("parse_llm_json: failed to extract JSON from response (len=%d)", len(text))
    return fallback


async def run_ffmpeg(*args: str, timeout: float = 14400.0) -> tuple[int, str]:
    """
    非同步呼叫 ffmpeg（自動加 -y -hide_banner）。
    回傳 (returncode, stderr_text)。
    """
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-hide_banner", "-loglevel", "warning", "-y", *args,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return -1, "ffmpeg timeout"
    return proc.returncode, stderr.decode(errors="replace")


async def run_ffprobe(*args: str) -> tuple[int, str, str]:
    """
    非同步呼叫 ffprobe。
    回傳 (returncode, stdout_text, stderr_text)。
    """
    proc = await asyncio.create_subprocess_exec(
        "ffprobe", *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()
    return proc.returncode, stdout.decode(errors="replace"), stderr.decode(errors="replace")
