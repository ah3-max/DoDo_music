"""
API-040 ~ API-041：儲存庫管理
"""
import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.models.db import StorageLibrary
from orchestrator.models.session import get_db
from orchestrator.storage_manager import StorageManager

router = APIRouter(prefix="/api/storage", tags=["storage"])
logger = logging.getLogger(__name__)


class LibraryCreate(BaseModel):
    label: str
    root_path: str
    priority: Optional[int] = None
    near_full_pct: int = 90


class LibraryUpdate(BaseModel):
    label: Optional[str] = None
    priority: Optional[int] = None
    is_active: Optional[bool] = None
    near_full_pct: Optional[int] = None


@router.get("/libraries")
async def list_libraries(db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(StorageLibrary).order_by(StorageLibrary.priority))
    rows = result.scalars().all()
    return {
        "data": [
            {
                "id": r.id, "label": r.label, "root_path": r.root_path,
                "priority": r.priority, "is_active": r.is_active,
                "near_full_pct": r.near_full_pct, "status": r.status,
                "marker_version": r.marker_version,
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ]
    }


@router.post("/libraries", status_code=201)
async def create_library(body: LibraryCreate, db: AsyncSession = Depends(get_db)):
    mgr = StorageManager(db)

    # 計算 priority
    if body.priority is None:
        from sqlalchemy import func
        res = await db.execute(select(func.max(StorageLibrary.priority)))
        max_p = res.scalar() or -1
        priority = max_p + 1
    else:
        priority = body.priority

    library = await mgr.init_library(body.root_path, body.label, priority, body.near_full_pct)
    return {"data": {"id": library.id, "label": library.label, "root_path": library.root_path}}


@router.put("/libraries/{lib_id}")
async def update_library(
    lib_id: str, body: LibraryUpdate, db: AsyncSession = Depends(get_db)
):
    result = await db.execute(select(StorageLibrary).where(StorageLibrary.id == lib_id))
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail={"error": "not_found",
                                                       "message": "儲存庫不存在"})
    if body.label is not None:
        row.label = body.label
    if body.priority is not None:
        row.priority = body.priority
    if body.is_active is not None:
        row.is_active = body.is_active
    if body.near_full_pct is not None:
        row.near_full_pct = body.near_full_pct
    await db.commit()
    return {"data": "ok"}


@router.delete("/libraries/{lib_id}")
async def remove_library(lib_id: str, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(StorageLibrary).where(StorageLibrary.id == lib_id))
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail={"error": "not_found",
                                                       "message": "儲存庫不存在"})
    row.is_active = False
    await db.commit()
    return {"data": "ok"}


@router.post("/libraries/{lib_id}/verify")
async def verify_library(lib_id: str, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(StorageLibrary).where(StorageLibrary.id == lib_id))
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail={"error": "not_found",
                                                       "message": "儲存庫不存在"})
    mgr = StorageManager(db)
    report = await mgr.verify_library(row)
    return {"data": report}
