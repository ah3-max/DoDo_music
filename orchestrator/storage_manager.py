"""
可插拔儲存庫管理（S-009 / D-035 / FR-004 / FR-015）。

init(path, label)        — 建標準目錄結構 + .bgmfactory-library.json + 登錄 DB
verify(library)          — 冪等掃描補回缺漏資料夾
resolve_library_for_new_job() — 依 priority 遞補、近滿跳過、全滿回錯誤
make_project_dir(library, date, genre, job_id) — 建 projects/<日期>__<類型>__<J-id>/
"""
import json
import logging
import os
import shutil
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.models.db import StorageLibrary

logger = logging.getLogger(__name__)

MARKER_FILENAME = ".bgmfactory-library.json"
MARKER_VERSION = 1
PROJECT_SUBDIRS = ["candidates", "selected", "cover", "ready", "rejected"]
LIBRARY_SUBDIRS = ["projects", "_archive"]


class StorageError(Exception):
    pass


class StorageManager:
    def __init__(self, db: AsyncSession):
        self._db = db

    # ------------------------------------------------------------------
    # init
    # ------------------------------------------------------------------

    async def init_library(
        self,
        root_path: str,
        label: str,
        priority: int = 0,
        near_full_pct: int = 90,
    ) -> StorageLibrary:
        """
        建立標準目錄結構與 .bgmfactory-library.json，登錄 DB。
        若已存在（同 root_path）則只更新 label/priority 並補缺漏目錄。
        """
        abs_path = os.path.abspath(root_path)

        # 建目錄結構
        os.makedirs(abs_path, exist_ok=True)
        for d in LIBRARY_SUBDIRS:
            os.makedirs(os.path.join(abs_path, d), exist_ok=True)

        # 查是否已登錄
        result = await self._db.execute(
            select(StorageLibrary).where(StorageLibrary.root_path == abs_path)
        )
        existing = result.scalar_one_or_none()

        if existing:
            existing.label = label
            existing.priority = priority
            existing.is_active = True
            existing.status = "active"
            await self._db.commit()
            lib = existing
        else:
            lib_id = str(uuid.uuid4())
            lib = StorageLibrary(
                id=lib_id,
                label=label,
                root_path=abs_path,
                priority=priority,
                near_full_pct=near_full_pct,
                status="active",
                is_active=True,
                marker_version=MARKER_VERSION,
            )
            self._db.add(lib)
            await self._db.commit()
            await self._db.refresh(lib)

        # 寫/更新標記檔
        marker = {
            "library_id": lib.id,
            "label": label,
            "version": MARKER_VERSION,
            "created_at": lib.created_at.isoformat()
            if hasattr(lib.created_at, "isoformat")
            else str(lib.created_at),
        }
        marker_path = os.path.join(abs_path, MARKER_FILENAME)
        with open(marker_path, "w", encoding="utf-8") as f:
            json.dump(marker, f, ensure_ascii=False, indent=2)

        logger.info("Library initialized: %s → %s", label, abs_path)
        return lib

    # ------------------------------------------------------------------
    # verify
    # ------------------------------------------------------------------

    async def verify_library(self, library: StorageLibrary) -> Dict[str, Any]:
        """
        冪等掃描庫目錄，補回缺漏的子資料夾；偵測離線狀態。
        回傳診斷報告。
        """
        root = library.root_path
        report: Dict[str, Any] = {
            "library_id": library.id,
            "root_path": root,
            "restored_dirs": [],
            "errors": [],
        }

        if not os.path.exists(root) or not os.access(root, os.W_OK):
            library.status = "offline"
            await self._db.commit()
            report["errors"].append(f"路徑不存在或不可寫：{root}")
            return report

        # 補頂層目錄
        for d in LIBRARY_SUBDIRS:
            full = os.path.join(root, d)
            if not os.path.exists(full):
                os.makedirs(full)
                report["restored_dirs"].append(d)

        # 補各 project 子目錄
        projects_dir = os.path.join(root, "projects")
        if os.path.isdir(projects_dir):
            for proj in os.listdir(projects_dir):
                proj_path = os.path.join(projects_dir, proj)
                if not os.path.isdir(proj_path):
                    continue
                for sub in PROJECT_SUBDIRS:
                    full_sub = os.path.join(proj_path, sub)
                    if not os.path.exists(full_sub):
                        os.makedirs(full_sub)
                        report["restored_dirs"].append(f"projects/{proj}/{sub}")

        # 更新狀態
        library.status = "active" if self._is_near_full(root, library.near_full_pct) is False else "full"
        await self._db.commit()
        return report

    # ------------------------------------------------------------------
    # resolve
    # ------------------------------------------------------------------

    async def resolve_library_for_new_job(self) -> StorageLibrary:
        """
        依 priority 由小到大挑第一個 active 且未近滿的庫。
        全部近滿/滿則拋 StorageError。
        """
        result = await self._db.execute(
            select(StorageLibrary)
            .where(StorageLibrary.is_active.is_(True))
            .order_by(StorageLibrary.priority.asc())
        )
        libraries = result.scalars().all()

        for lib in libraries:
            root = lib.root_path
            # 偵測離線
            if not os.path.exists(root) or not os.access(root, os.W_OK):
                lib.status = "offline"
                await self._db.commit()
                continue

            if self._is_near_full(root, lib.near_full_pct):
                lib.status = "full"
                await self._db.commit()
                continue

            lib.status = "active"
            await self._db.commit()
            return lib

        raise StorageError(
            "所有儲存庫均近滿、離線或不可用，請新增儲存庫或清理空間。"
        )

    # ------------------------------------------------------------------
    # make_project_dir
    # ------------------------------------------------------------------

    async def make_project_dir(
        self,
        library: StorageLibrary,
        date_str: str,
        genre_slug: str,
        job_id: str,
    ) -> str:
        """
        建立 {library.root_path}/projects/{date}_{genre}_{job_id}/ 及其子目錄。
        回傳完整路徑。
        命名格式：建立日期__類型__J-id（D-035）
        """
        folder_name = f"{date_str}__{genre_slug}__{job_id}"
        project_path = os.path.join(library.root_path, "projects", folder_name)

        for sub in PROJECT_SUBDIRS:
            os.makedirs(os.path.join(project_path, sub), exist_ok=True)

        logger.info("Project dir created: %s", project_path)
        return project_path

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _is_near_full(path: str, threshold_pct: int) -> bool:
        try:
            stat = shutil.disk_usage(path)
            used_pct = (stat.used / stat.total) * 100
            return used_pct >= threshold_pct
        except Exception:
            return False
