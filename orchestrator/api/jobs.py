"""
API-001 ~ API-008：任務相關端點

GET  /api/jobs                   — 佇列（依 priority）
GET  /api/jobs/:id               — 單支任務全貌
POST /api/jobs                   — 觸發一輪
PATCH /api/jobs/:id              — 更新優先序/暫停/恢復/封存
GET  /api/jobs/:id/assets        — 候選/產物
POST /api/jobs/:id/gate/:gate/approve
POST /api/jobs/:id/gate/:gate/reject
POST /api/jobs/:id/uploaded      — 標記上傳完成（API-008）
"""
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.models.db import Asset, VideoJob
from orchestrator.models.id_gen import next_job_id
from orchestrator.models.session import get_db
from orchestrator.storage_manager import StorageManager

router = APIRouter(prefix="/api/jobs", tags=["jobs"])
logger = logging.getLogger(__name__)

STAGE_NAMES = ["選材", "DNA腳本", "生圖選圖", "圖生影片", "音樂製作", "文案", "待上傳"]
GATE_KEYS = ["dna", "img", "music", "upload"]
# gate → 觸發該 gate 的 completed_stage（reject 時退回重跑）
GATE_STAGE = {"dna": 1, "img": 2, "music": 4, "upload": 6}


# ── Pydantic schemas ──────────────────────────────────────────────────────────

class JobCreate(BaseModel):
    template_id: Optional[str] = None
    title_hint: Optional[str] = None
    length_target_min: int = 60


class JobPatch(BaseModel):
    priority: Optional[int] = None
    status: Optional[str] = None   # paused / render / archived


class GateAction(BaseModel):
    note: Optional[str] = None


# ── Helpers ───────────────────────────────────────────────────────────────────

def _job_row(job: VideoJob) -> Dict[str, Any]:
    return {
        "id": job.id,
        "title": job.title,
        "length_target_min": job.length_target_min,
        "stage": job.stage,
        "stage_name": STAGE_NAMES[job.stage] if 0 <= job.stage < len(STAGE_NAMES) else "?",
        "status": job.status,
        "priority": job.priority,
        "gate_state": job.gate_state,
        "uploaded_at": job.uploaded_at.isoformat() if job.uploaded_at else None,
        "error_reason": job.error_reason,
        "project_dir": job.project_dir,
        "created_at": job.created_at.isoformat(),
        "updated_at": job.updated_at.isoformat(),
    }


async def _get_job_or_404(job_id: str, db: AsyncSession) -> VideoJob:
    result = await db.execute(
        select(VideoJob).where(VideoJob.id == job_id,
                               VideoJob.status != "archived")
    )
    job = result.scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail={"error": "not_found",
                                                      "message": "找不到任務"})
    return job


# ── Routes ────────────────────────────────────────────────────────────────────

@router.get("")
async def list_jobs(
    status: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
):
    stmt = (
        select(VideoJob)
        .where(VideoJob.status != "archived")
        .order_by(VideoJob.priority.asc(), VideoJob.created_at.asc())
    )
    if status:
        stmt = stmt.where(VideoJob.status == status)
    result = await db.execute(stmt)
    jobs = result.scalars().all()
    return {"data": [_job_row(j) for j in jobs]}


@router.get("/{job_id}")
async def get_job(job_id: str, db: AsyncSession = Depends(get_db)):
    job = await _get_job_or_404(job_id, db)
    return {"data": _job_row(job)}


@router.post("", status_code=201)
async def create_job(body: JobCreate, db: AsyncSession = Depends(get_db)):
    job_id = await next_job_id(db)
    title = body.title_hint or f"影片 {job_id}"

    # 解析儲存庫
    from orchestrator.config import settings
    mgr = StorageManager(db)
    try:
        library = await mgr.resolve_library_for_new_job()
    except Exception as e:
        raise HTTPException(status_code=503, detail={
            "error": "no_library", "message": str(e)
        })

    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo
    from orchestrator.config import settings
    today = _dt.now(ZoneInfo(settings.timezone)).strftime("%Y-%m-%d")
    genre_slug = "bgm"
    project_dir = await mgr.make_project_dir(library, today, genre_slug, job_id)

    # 計算 priority（末尾 + 1）
    from sqlalchemy import func
    res = await db.execute(
        select(func.max(VideoJob.priority)).where(VideoJob.status != "archived")
    )
    max_prio = res.scalar() or 0

    job = VideoJob(
        id=job_id,
        title=title,
        length_target_min=body.length_target_min,
        stage=0,
        status="queue",
        priority=max_prio + 1,
        library_id=library.id,
        project_dir=project_dir,
        gate_state={},
    )
    db.add(job)
    await db.commit()
    await db.refresh(job)
    logger.info("Created job %s → %s", job_id, project_dir)
    return {"data": {"id": job.id, "status": job.status, "stage": job.stage}}


@router.patch("/{job_id}")
async def patch_job(job_id: str, body: JobPatch, db: AsyncSession = Depends(get_db)):
    job = await _get_job_or_404(job_id, db)

    if body.priority is not None:
        job.priority = body.priority
    if body.status is not None:
        allowed = ("paused", "render", "archived", "queue")
        if body.status not in allowed:
            raise HTTPException(status_code=422, detail={
                "error": "invalid_status", "message": f"status 必須為 {allowed}"
            })
        job.status = body.status

    await db.commit()
    return {"data": _job_row(job)}


@router.get("/{job_id}/assets")
async def get_assets(job_id: str, db: AsyncSession = Depends(get_db)):
    await _get_job_or_404(job_id, db)
    result = await db.execute(
        select(Asset).where(Asset.job_id == job_id)
        .order_by(Asset.type, Asset.variant_index)
    )
    assets = result.scalars().all()
    return {
        "data": [
            {
                "id": a.id,
                "type": a.type,
                "variant_index": a.variant_index,
                "path": a.path,
                "is_winner": a.is_winner,
                "is_rejected": a.is_rejected,
                "status": a.status,
            }
            for a in assets
        ]
    }


@router.post("/{job_id}/gate/{gate}/approve")
async def gate_approve(
    job_id: str, gate: str, body: GateAction, db: AsyncSession = Depends(get_db)
):
    if gate not in GATE_KEYS:
        raise HTTPException(status_code=404, detail={"error": "not_found",
                                                      "message": "關卡不存在"})
    job = await _get_job_or_404(job_id, db)
    gate_state: dict = dict(job.gate_state or {})
    if gate_state.get(gate) != "pending":
        raise HTTPException(status_code=409, detail={
            "error": "conflict", "message": "此關卡目前不在等待審批"
        })

    gate_state[gate] = "approved"
    job.gate_state = gate_state
    job.status = "queue"   # 讓迴圈接手續跑下一階段（不是 render）
    await db.commit()
    return {"data": {"id": job_id, "gate": gate, "status": "approved"}}


@router.post("/{job_id}/gate/{gate}/reject")
async def gate_reject(
    job_id: str, gate: str, body: GateAction, db: AsyncSession = Depends(get_db)
):
    if gate not in GATE_KEYS:
        raise HTTPException(status_code=404, detail={"error": "not_found",
                                                      "message": "關卡不存在"})
    job = await _get_job_or_404(job_id, db)
    gate_state: dict = dict(job.gate_state or {})
    if gate_state.get(gate) != "pending":
        raise HTTPException(status_code=409, detail={
            "error": "conflict", "message": "此關卡目前不在等待審批"
        })

    gate_state[gate] = "rejected"
    job.gate_state = gate_state
    job.stage = GATE_STAGE[gate]   # 退回產生此關的階段重跑
    job.status = "queue"
    await db.commit()
    return {"data": {"id": job_id, "gate": gate, "status": "rejected"}}


@router.post("/{job_id}/uploaded")
async def mark_uploaded(job_id: str, db: AsyncSession = Depends(get_db)):
    """API-008：操作者標記「上傳完成」，記 uploaded_at 並寫稽核 log。"""
    job = await _get_job_or_404(job_id, db)
    if job.uploaded_at:
        return {"data": {"id": job_id, "uploaded_at": job.uploaded_at.isoformat()}}

    now = datetime.now(timezone.utc)
    job.uploaded_at = now
    job.status = "uploaded"   # 上傳完成＝轉終態（D-041），使「待上傳」語意單一（status==ready）
    await db.commit()

    logger.info("AUDIT uploaded_at job=%s at=%s", job_id, now.isoformat())
    return {"data": {"id": job_id, "uploaded_at": now.isoformat()}}
