"""
FastAPI 入口（S-001 / S-007）

端口：3500（D-028）
Dashboard 靜態頁：GET /  → dashboard/bgm-factory-console.html
"""
import asyncio
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from orchestrator.api import (
    config, hardware, jobs, nodes, notifications, providers, storage,
)
from orchestrator.config import settings
from orchestrator.resources import get_governor
from orchestrator.scheduler import get_scheduler_service
from orchestrator.statemachine import run_job_loop
from orchestrator.storage_manager import StorageManager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s — %(message)s",
)
logger = logging.getLogger(__name__)

DASHBOARD_DIR = os.path.join(os.path.dirname(__file__), "..", "dashboard")


async def _seed_comfy_nodes(db) -> None:
    """首次啟動以 COMFY_ENDPOINTS 種入 comfy_node（已存在 endpoint 則略過）。"""
    import uuid as _uuid

    from sqlalchemy import select

    from orchestrator.models.db import ComfyNode

    for ep in settings.comfy_endpoint_list:
        ep = ep.rstrip("/")
        exists = (await db.execute(
            select(ComfyNode.id).where(ComfyNode.endpoint == ep)
        )).scalar_one_or_none()
        if exists:
            continue
        db.add(ComfyNode(
            id=str(_uuid.uuid4()),
            name=ep.split("://")[-1],   # 預設名取 host:port，可在 Dashboard 改
            endpoint=ep,
            kind="comfyui",
        ))
        logger.info("Seeded comfy_node from COMFY_ENDPOINTS: %s", ep)
    await db.commit()


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("BGM Factory orchestrator starting on port %d", settings.port)

    # 自動 init 主儲存庫
    try:
        from orchestrator.models.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            mgr = StorageManager(db)
            await mgr.init_library(
                settings.storage_root,
                label="預設主儲存庫",
                priority=0,
            )
    except Exception as e:
        logger.warning("Storage init warning: %s", e)

    # 首次啟動：以 COMFY_ENDPOINTS env 為來源 seed comfy_node（D-A，向後相容）
    try:
        from orchestrator.models.session import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            await _seed_comfy_nodes(db)
    except Exception as e:
        logger.warning("ComfyNode seed warning: %s", e)

    # 初始化資源治理器
    get_governor()

    # S-011：啟動 APScheduler 每日排程
    scheduler = get_scheduler_service()
    try:
        await scheduler.start()
    except Exception as e:
        logger.warning("Scheduler start warning: %s", e)

    # S-010：啟動任務推進主迴圈
    loop_task = asyncio.create_task(run_job_loop(), name="job-loop")

    yield

    # 關閉時清理
    loop_task.cancel()
    try:
        await loop_task
    except asyncio.CancelledError:
        pass

    await scheduler.stop()
    logger.info("BGM Factory orchestrator shutting down")


app = FastAPI(
    title="BGM Factory",
    description="本地背景音樂影片自動產線",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── API 路由 ─────────────────────────────────────────────────────────────────
app.include_router(jobs.router)
app.include_router(config.router)
app.include_router(hardware.router)
app.include_router(providers.router)
app.include_router(nodes.router)
app.include_router(storage.router)
app.include_router(notifications.router)

# ── 資源治理 API ──────────────────────────────────────────────────────────────
from fastapi import APIRouter as _APIRouter

_gov_router = _APIRouter(tags=["resources"])


@_gov_router.get("/api/resources/status")
async def resource_status():
    return {"data": get_governor().get_status()}


@_gov_router.post("/api/resources/release-all")
async def resource_release_all():
    await get_governor().release_all()
    return {"data": "all tasks released"}


@_gov_router.put("/api/resources/limits")
async def update_resource_limits(limits: dict):
    """limits: { "cpu_light": 8, "gpu_interactive": 2, "gpu_heavy": 2 }"""
    gov = get_governor()
    for cls, val in limits.items():
        if isinstance(val, int) and val > 0:
            gov.set_limit(cls, val)
    return {"data": gov.get_status()["limits"]}


app.include_router(_gov_router)

# ── 健康檢查 ──────────────────────────────────────────────────────────────────

@app.get("/health", tags=["system"])
async def health():
    return {
        "status": "ok",
        "service": "bgm-factory",
        "port": settings.port,
    }


# ── Dashboard 靜態頁 ──────────────────────────────────────────────────────────
dashboard_index = os.path.join(DASHBOARD_DIR, "bgm-factory-console.html")


@app.get("/", include_in_schema=False)
async def serve_dashboard():
    if os.path.exists(dashboard_index):
        return FileResponse(dashboard_index)
    return {"message": "Dashboard not found"}


if os.path.isdir(DASHBOARD_DIR):
    app.mount("/dashboard", StaticFiles(directory=DASHBOARD_DIR), name="dashboard")
