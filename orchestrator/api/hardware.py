"""
API-030：硬體監控（即時 + 趨勢）
API-031：動作紀錄

硬體資料由後端低頻取樣 + 快取（D-026），前端低頻取已彙整結果（不增工作站負擔）。
即時讀數走 _hw_cache（TTL）；歷史趨勢由排程器每 HW_SAMPLE_INTERVAL_SECS 取樣寫
hardware_sample（S-026 Unit C），GET 時依粒度在 Python 端分桶彙整。
"""
import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, Query
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.models.session import get_db

router = APIRouter(tags=["hardware"])
logger = logging.getLogger(__name__)

# 取樣與保留參數（D-026/D-027：低頻、不增負擔）
HW_SAMPLE_INTERVAL_SECS = 60
HW_RETENTION_DAYS = 35

# 即時讀數快取（低頻取樣，D-026）
_hw_cache: Dict[str, Any] = {}
_hw_cache_ts: float = 0.0
_hw_cache_ttl: float = 15.0  # 秒

# 粒度 → (每桶秒數, 桶數)；窗 = 桶數 × 每桶秒數
_GRAN: Dict[str, Tuple[int, int]] = {
    "30m": (1800, 48),      # 24 小時
    "1h":  (3600, 48),      # 2 天
    "1d":  (86400, 30),     # 30 天
    "1w":  (604800, 26),    # ~半年
    "1mo": (2592000, 12),   # 12 個月（30 天/桶）
}

# 動作紀錄（記憶體 ring buffer，生產環境可改寫 DB）
_action_log: List[Dict[str, Any]] = []
_LOG_MAX = 500


def append_log(action: str, detail: str = "", job_id: Optional[str] = None):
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


async def _sample_node(client, node) -> Dict[str, Any]:
    """取單一 ComfyUI 節點 /system_stats（D-B：節點 GPU/VRAM）。

    繞過容器無 GPU passthrough：改打節點 HTTP API。ComfyUI /system_stats 的 devices
    回 VRAM total/free（bytes），但不回 util%/temp → 誠實標 None（前端顯示 N/A）。
    latency_ms 取 Part 2 測試寫回的 last_latency_ms（呼應「測試秒數出現在硬體監控」）。
    """
    entry: Dict[str, Any] = {
        "name": node.name, "endpoint": node.endpoint, "kind": node.kind,
        "latency_ms": node.last_latency_ms, "online": False, "gpus": [],
    }
    try:
        stats = await client.system_stats(node.endpoint, timeout=3.0)
    except Exception:
        return entry   # 離線/逾時：online=False，不拋（不卡 UI）
    entry["online"] = True
    for i, dev in enumerate(stats.get("devices", []) or []):
        total = dev.get("vram_total") or 0
        free = dev.get("vram_free") or 0
        used = (total - free) if total else 0
        entry["gpus"].append({
            "index": dev.get("index", i),
            "name": dev.get("name", ""),
            "type": dev.get("type", ""),
            "util_pct": None,                                   # ComfyUI 不回 → N/A
            "vram_used_mb": round(used / 1048576, 1) if total else 0.0,
            "vram_total_mb": round(total / 1048576, 1) if total else 0.0,
            "temp_c": None,                                     # ComfyUI 不回 → N/A
        })
    return entry


async def _sample_nodes(db: AsyncSession) -> List[Dict[str, Any]]:
    """逐節點（active）取 /system_stats，並行採集（D-026 低頻；逐節點 3s 逾時錯開）。"""
    from orchestrator.clients.comfy import get_comfy_client
    from orchestrator.models.db import ComfyNode

    nodes = (await db.execute(
        select(ComfyNode).where(ComfyNode.is_active.is_(True))
        .order_by(ComfyNode.created_at)
    )).scalars().all()
    if not nodes:
        return []
    client = get_comfy_client()
    return list(await asyncio.gather(*[_sample_node(client, n) for n in nodes]))


async def sample_and_store(db: AsyncSession) -> None:
    """排程器呼叫：取一次樣寫入 hardware_sample，並裁剪保留窗外的舊樣本。"""
    from orchestrator.models.db import HardwareSample

    sample = await _sample_hardware()
    db.add(HardwareSample(
        cpu_pct=sample["cpu_pct"],
        ram_pct=sample["ram_pct"],
        gpus=sample["gpus"],
    ))
    cutoff = datetime.now(timezone.utc) - timedelta(days=HW_RETENTION_DAYS)
    await db.execute(delete(HardwareSample).where(HardwareSample.ts < cutoff))
    await db.commit()


def _stat(vals: List[float]) -> Dict[str, float]:
    if not vals:
        return {"avg": 0.0, "min": 0.0, "max": 0.0}
    return {
        "avg": round(sum(vals) / len(vals), 1),
        "min": round(min(vals), 1),
        "max": round(max(vals), 1),
    }


def _aggregate(rows, bucket_secs: int, n_buckets: int, now_ts: float) -> List[Dict[str, Any]]:
    """把樣本列依桶寬分桶，回傳每桶 cpu/ram/GPU util 的 avg/min/max（供前端 K 線高低範圍）。

    cpu/ram/各 GPU util 皆回 {avg,min,max}；GPU vram_pct 取桶內平均、temp 取桶內 max
    （刻意看峰值溫度，非平均），此行為由 tests/test_hardware.py 鎖定。
    """
    start = now_ts - bucket_secs * n_buckets
    buckets: Dict[int, Dict[str, Any]] = {}
    for r in rows:
        ts = r.ts.timestamp()
        bi = int((ts - start) // bucket_secs)
        if bi < 0 or bi >= n_buckets:
            continue
        b = buckets.setdefault(bi, {"cpu": [], "ram": [], "gpus": {}})
        b["cpu"].append(r.cpu_pct)
        b["ram"].append(r.ram_pct)
        for g in (r.gpus or []):
            gi = g.get("index")
            gb = b["gpus"].setdefault(gi, {"name": g.get("name", ""), "util": [], "vram_pct": [], "temp": []})
            gb["util"].append(g.get("util_pct", 0))
            tot = g.get("vram_total_mb") or 0
            gb["vram_pct"].append(100.0 * g.get("vram_used_mb", 0) / tot if tot else 0)
            gb["temp"].append(g.get("temp_c", 0))

    series: List[Dict[str, Any]] = []
    for bi in sorted(buckets):
        b = buckets[bi]
        gpus = []
        for gi in sorted(b["gpus"], key=lambda x: (x is None, x)):
            gb = b["gpus"][gi]
            gpus.append({
                "index": gi,
                "name": gb["name"],
                "util": _stat(gb["util"]),   # {avg,min,max}：GPU 使用率 K 線高低範圍（gap①，唯一消費者是前端 _hwChart）
                "vram_pct": round(sum(gb["vram_pct"]) / len(gb["vram_pct"]), 1) if gb["vram_pct"] else 0,
                "temp": round(max(gb["temp"]), 1) if gb["temp"] else 0,
            })
        series.append({
            "t": datetime.fromtimestamp(start + bi * bucket_secs, timezone.utc).isoformat(),
            "cpu": _stat(b["cpu"]),
            "ram": _stat(b["ram"]),
            "gpus": gpus,
        })
    return series


@router.get("/api/hardware")
async def get_hardware(
    granularity: str = Query("realtime", regex="^(realtime|30m|1h|1d|1w|1mo)$"),
    db: AsyncSession = Depends(get_db),
):
    global _hw_cache, _hw_cache_ts
    now = time.time()

    if granularity == "realtime":
        if now - _hw_cache_ts > _hw_cache_ttl or not _hw_cache:
            sample = await _sample_hardware()          # 編排器宿主（psutil/nvidia-smi）
            sample["nodes"] = await _sample_nodes(db)  # 各 ComfyUI 節點（D-B）
            _hw_cache = sample
            _hw_cache_ts = now
        return {"data": _hw_cache}

    # 歷史趨勢：查 hardware_sample，依粒度分桶彙整（S-026 Unit C）
    from orchestrator.models.db import HardwareSample
    bucket_secs, n_buckets = _GRAN[granularity]
    window_start = datetime.now(timezone.utc) - timedelta(seconds=bucket_secs * n_buckets)
    rows = (await db.execute(
        select(HardwareSample)
        .where(HardwareSample.ts >= window_start)
        .order_by(HardwareSample.ts)
    )).scalars().all()
    series = _aggregate(rows, bucket_secs, n_buckets, now)
    return {"data": {"granularity": granularity, "series": series}}


@router.get("/api/logs")
async def get_logs(limit: int = Query(100, le=500)):
    return {"data": list(reversed(_action_log))[:limit]}
