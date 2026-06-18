"""
自動保留清理（S-019 / FR-016 / FR-063 / D-034）。

依 RetentionConfig 分層，對「已標記上傳完成（uploaded_at 不為空）」的任務，
逐 tier 到期刪除對應子目錄的媒體檔；封面/文案/DNA row 永久保留。

時鐘基準（決策 2026-06-18，A 案）：所有 tier 一律以 uploaded_at 起算
（到期 = uploaded_at + days）。未標上傳完成＝完全不清（FR-063）。
RetentionConfig.trigger 欄目前「不改變時鐘」——upload / complete 皆等同
uploaded_at 起算；該欄保留待未來導入 completed_at 時啟用（追蹤見
docs/2026-06-18_S-019-保留清理-實作說明與追蹤項.md）。

設計分層（便於純函式單元測試，少依賴 DB/FS）：
  is_expired(uploaded_at, days, now)     純函式：是否已過保留天數
  _is_deletable_media(filename)          純函式：此檔是否屬「可刪媒體」
  plan_deletions(jobs, configs, now)     純函式：算出哪些 (job, tier) 到期、要掃哪些目錄
  execute_deletions(plan, dry_run)       只碰檔案系統：實刪 + 釋放空間 + AUDIT log
  run_retention_sweep(db, now, dry_run)  查 DB 後串起來（排程每日呼叫）

刪除判準採「保守 allowlist」：只刪已知媒體副檔名、且非受保護檔名/副檔名的檔；
拿不準的非媒體檔（.json/.txt/未知副檔名）一律不刪（D-034 白名單明確、預設保守）。
任務 DB row 永不硬刪（NG-008）——本模組只刪媒體檔，從不發 DELETE SQL。
"""
import logging
import os
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.models.db import RetentionConfig, VideoJob

logger = logging.getLogger(__name__)

# 可刪的媒體副檔名（保守 allowlist；不在此清單一律不刪）
_MEDIA_EXTS = {
    ".mp4", ".mkv", ".mov", ".webm", ".avi",          # 影片
    ".png", ".jpg", ".jpeg", ".webp", ".bmp",         # 影像
    ".wav", ".mp3", ".flac", ".m4a", ".aac", ".ogg",  # 音檔
}
# 永不刪的檔名（即使副檔名是媒體；ready/ 內的封面副本）
_PROTECTED_NAMES = {"cover.jpg"}
# 永不刪的副檔名（文案 / 中繼資料）
_PROTECTED_EXTS = {".txt", ".json"}

# tier → 要清的子目錄（D-034）。
# cover/ 不在任何 tier → 封面永久保留（天然安全）。
_TIER_DIRS = {
    "rejected": ["rejected", "candidates"],  # 落選與原始候選（含勝者原始素材）
    "selected": ["selected"],                # 選用中間檔
    "final": ["ready"],                      # 成片 final.*（文案/封面副本受保護不刪）
}

# 排程：每日清理時間（本地時區，由 scheduler 套 settings.timezone）。
# 與每日建任務（預設 02:00）錯開，避免同時段搶資源。
RETENTION_SWEEP_HOUR = 4
RETENTION_SWEEP_MINUTE = 0


# ---------------------------------------------------------------------------
# 純函式：到期判定 / 可刪判定 / 規劃
# ---------------------------------------------------------------------------

def is_expired(uploaded_at, days: int, now: datetime) -> bool:
    """到期 = now >= uploaded_at + days。uploaded_at 為 None 一律 False（FR-063）。"""
    if uploaded_at is None:
        return False
    return now >= uploaded_at + timedelta(days=days)


def _is_deletable_media(filename: str) -> bool:
    """檔案是否屬「可刪媒體」：媒體副檔名、且非受保護檔名/副檔名。"""
    name = os.path.basename(filename)
    ext = os.path.splitext(name)[1].lower()
    if name in _PROTECTED_NAMES:
        return False
    if ext in _PROTECTED_EXTS:
        return False
    return ext in _MEDIA_EXTS


def plan_deletions(jobs, configs: dict, now: datetime) -> list:
    """
    純函式：算出每個 (job, tier) 是否到期該清，回傳清理計畫（不碰 DB/FS）。

    jobs    — 物件序列，需有 .id / .project_dir / .uploaded_at
    configs — {tier: RetentionConfig-like}，需有 .days / .enabled
    回傳     — [{"job_id", "project_dir", "tier", "dirs": [絕對路徑...]}]
    """
    plan = []
    for job in jobs:
        # 防呆：未標上傳完成一律不清（FR-063；呼叫端 SQL 已過濾，此為第二層保險）
        if job.uploaded_at is None:
            continue
        for tier, cfg in configs.items():
            if not cfg.enabled:
                continue
            if not is_expired(job.uploaded_at, cfg.days, now):
                continue
            dirs = [
                os.path.join(job.project_dir, sub)
                for sub in _TIER_DIRS.get(tier, [])
            ]
            if not dirs:
                continue
            plan.append({
                "job_id": job.id,
                "project_dir": job.project_dir,
                "tier": tier,
                "dirs": dirs,
            })
    return plan


# ---------------------------------------------------------------------------
# 檔案系統：執行刪除 + 稽核
# ---------------------------------------------------------------------------

def execute_deletions(plan: list, dry_run: bool = False) -> dict:
    """
    依計畫掃描目錄、刪除可刪媒體檔，並寫稽核 log。
    dry_run=True 時只計數不實刪。回傳彙整報告。
    """
    report = {"deletions": [], "errors": []}
    for entry in plan:
        files_deleted = 0
        freed_bytes = 0
        for d in entry["dirs"]:
            if not os.path.isdir(d):
                continue  # 目錄不存在（離線庫/未產生）→ 略過，不報錯
            for root, _subdirs, files in os.walk(d):
                for fn in files:
                    if not _is_deletable_media(fn):
                        continue
                    fpath = os.path.join(root, fn)
                    try:
                        size = os.path.getsize(fpath)
                        if not dry_run:
                            os.remove(fpath)
                        files_deleted += 1
                        freed_bytes += size
                    except OSError as e:
                        report["errors"].append({"path": fpath, "error": str(e)})
        if files_deleted:
            freed_mb = freed_bytes / (1024 * 1024)
            logger.info(
                "AUDIT retention %sdelete job=%s tier=%s files=%d freed=%.1fMB",
                "dry-run " if dry_run else "",
                entry["job_id"], entry["tier"], files_deleted, freed_mb,
            )
            report["deletions"].append({
                "job_id": entry["job_id"],
                "tier": entry["tier"],
                "files": files_deleted,
                "freed_mb": round(freed_mb, 2),
                "dry_run": dry_run,
            })
    return report


# ---------------------------------------------------------------------------
# 入口：查 DB → 規劃 → 執行
# ---------------------------------------------------------------------------

async def run_retention_sweep(
    db: AsyncSession,
    now: datetime = None,
    dry_run: bool = False,
) -> dict:
    """
    每日保留清理掃描（排程呼叫）。

    1. 載入 RetentionConfig；全部 disabled → 直接跳過。
    2. 撈 uploaded_at 不為空且未 archived 的 job（FR-063：未上傳完成不碰）。
    3. plan_deletions → execute_deletions。
    任務 DB row 永不硬刪（本函式不發任何 DELETE SQL）。
    """
    if now is None:
        now = datetime.now(timezone.utc)

    cfg_rows = (await db.execute(select(RetentionConfig))).scalars().all()
    configs = {r.tier: r for r in cfg_rows}
    if not any(r.enabled for r in cfg_rows):
        logger.info("retention sweep: 所有 tier 皆關閉，略過")
        return {"deletions": [], "errors": [], "jobs_considered": 0}

    jobs = (await db.execute(
        select(VideoJob).where(
            VideoJob.uploaded_at.is_not(None),   # FR-063：核心把關
            VideoJob.status != "archived",
        )
    )).scalars().all()

    plan = plan_deletions(jobs, configs, now)
    report = execute_deletions(plan, dry_run=dry_run)
    report["jobs_considered"] = len(jobs)
    logger.info(
        "retention sweep done: jobs=%d deletions=%d errors=%d dry_run=%s",
        len(jobs), len(report["deletions"]), len(report["errors"]), dry_run,
    )
    return report
