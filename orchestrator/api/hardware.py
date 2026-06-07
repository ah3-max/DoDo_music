"""
API-030：硬體監控（即時 + 趨勢）
API-031：動作紀錄

硬體資料由後端低頻取樣 + 快取（D-026），前端低頻取已彙整結果（不增工作站負擔）。
"""
import asyncio
import logging
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.models.session import get_db

router = APIRouter(tags=["hardware"])
logger = logging.getLogger(__name__)

# 硬體讀數快取（低頻取樣，D-026）
_hw_cache: Dict[str, Any] = {}
_hw_cache_ts: float = 0.0
_hw_cache_ttl: float = 15.0  # 秒

# 動作紀錄（記憶體 ring buffer，生產環境可改寫 DB）
_action_log: List[Dict[str, Any]] = []
_LOG_MAX = 500


def append_log(action: str, detail: str = "", job_id: Optional[str] = None):
    from datetime import datetime, timezone
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "action": action,
        "detail": detail,
        "job_id": job_id,
    }
    _action_log.append(entry)
    if len(_action_log) > _LOG_MAX:
        _action_log.pop(0)


async def _sample_hardware() -> Dict[str, Any]:
    """低頻取樣系統資源，使用 nvidia-smi 取 GPU 資訊。"""
    result: Dict[str, Any] = {
        "cpu_pct": 0.0,
        "ram_pct": 0.0,
        "gpus": [],
        "sampled_at": time.time(),
    }
    try:
        import psutil
        result["cpu_pct"] = psutil.cpu_percent(interval=0.5)
        vm = psutil.virtual_memory()
        result["ram_pct"] = vm.percent
    except ImportError:
        pass

    try:
        proc = await asyncio.create_subprocess_exec(
            "nvidia-smi",
            "--query-gpu=index,name,utilization.gpu,memory.used,memory.total,temperature.gpu",
            "--format=csv,noheader,nounits",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=5.0)
        for line in stdout.decode().strip().splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 6:
                result["gpus"].append({
                    "index": int(parts[0]),
                    "name": parts[1],
                    "util_pct": float(parts[2]),
                    "vram_used_mb": float(parts[3]),
                    "vram_total_mb": float(parts[4]),
                    "temp_c": float(parts[5]),
                })
    except Exception:
        pass

    return result


@router.get("/api/hardware")
async def get_hardware(
    granularity: str = Query("realtime", regex="^(realtime|30m|1h|1d|1w|1mo)$"),
):
    global _hw_cache, _hw_cache_ts
    now = time.time()

    if granularity == "realtime":
        if now - _hw_cache_ts > _hw_cache_ttl or not _hw_cache:
            _hw_cache = await _sample_hardware()
            _hw_cache_ts = now
        return {"data": _hw_cache}

    # 歷史趨勢：v1 先回空陣列（S-026 實作完整版）
    return {"data": {"granularity": granularity, "series": []}}


@router.get("/api/logs")
async def get_logs(limit: int = Query(100, le=500)):
    return {"data": list(reversed(_action_log))[:limit]}
