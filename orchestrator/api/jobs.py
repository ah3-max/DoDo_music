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
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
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

KEYWORDS_CAP = 30    # 每任務自帶關鍵字上限（H-7）


def _clean_keywords(raw: Optional[List[str]], cap: int = KEYWORDS_CAP) -> list[str]:
    """清理自帶關鍵字：去空白、濾非字串/空字串、上限截斷（H-7）。"""
    return [k.strip() for k in (raw or []) if isinstance(k, str) and k.strip()][:cap]


# ── Pydantic schemas ──────────────────────────────────────────────────────────

class JobCreate(BaseModel):
    template_id: Optional[str] = None
    title_hint: Optional[str] = None
    # None → 依模型能力自動建議（FR-009/P5；D-040 例外：跨 §4.4「JobCreate 只 B 軌改」，
    # 已於接手說明 §4.4 表格註記並通知 B 軌，衝突面僅此欄）
    length_target_min: Optional[int] = None
    keywords: Optional[List[str]] = None    # 2026-09-14：這支自己的趨勢關鍵字（避免全域覆蓋）


class JobPatch(BaseModel):
    priority: Optional[int] = None
    status: Optional[str] = None   # paused / render / archived


class GateAction(BaseModel):
    note: Optional[str] = None


# ── Helpers ───────────────────────────────────────────────────────────────────

def _job_row(job: VideoJob) -> Dict[str, Any]:
    # Bug D-1/D-2：stage 完成第 6 站後會 +1 到 7（>6），顯示需夾界，避免「8/7 · undefined/?」。
    total = len(STAGE_NAMES)                       # 7
    clamped = max(0, min(job.stage, total - 1))
    return {
        "id": job.id,
        "title": job.title,
        "length_target_min": job.length_target_min,
        "stage": job.stage,
        "stage_display": min(job.stage + 1, total),   # 1-based，夾在 total（7/7）
        "stage_total": total,
        "stage_name": STAGE_NAMES[clamped],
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


@router.get("/length-suggestion")
async def get_length_suggestion(db: AsyncSession = Depends(get_db)):
    """FR-009：依模型能力回建議片長 + 上下限 + 依據（前端『立即觸發』對話框預填用）。

    注意：須在 `GET /{job_id}` 之前註冊，否則 'length-suggestion' 會被當成 job_id。
    """
    from orchestrator.services.length import length_suggestion
    return {"data": await length_suggestion(db)}


@router.get("/{job_id}")
async def get_job(job_id: str, db: AsyncSession = Depends(get_db)):
    job = await _get_job_or_404(job_id, db)
    return {"data": _job_row(job)}


@router.post("", status_code=201)
async def create_job(body: JobCreate, db: AsyncSession = Depends(get_db)):
    job_id = await next_job_id(db)
    title = body.title_hint or f"影片 {job_id}"

    # 片長：未指定 → 依模型能力建議（FR-009）
    if body.length_target_min is not None:
        length_min = body.length_target_min
    else:
        from orchestrator.services.length import length_suggestion
        length_min = (await length_suggestion(db))["suggested_min"]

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
    # 把這支的 keywords 夾在 gate_state（selection 階段優先讀它，H-7）
    _own_kw = _clean_keywords(body.keywords)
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
        length_target_min=length_min,
        stage=0,
        status="queue",
        priority=max_prio + 1,
        library_id=library.id,
        project_dir=project_dir,
        gate_state=({"_keywords": _own_kw} if _own_kw else {}),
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
        prev_status = job.status
        job.status = body.status
        # G-02（P-A）：error→queue 視為操作者「重試」，一併清停損計數（記憶體＋持久化的
        # gate_state['_stoploss']），否則重排後主迴圈一跑就再撞同一個上限、原地死。
        # paused→queue（暫停後恢復）不清，維持既有累計。
        if prev_status == "error" and body.status == "queue":
            from orchestrator.stoploss import get_stoploss_manager
            get_stoploss_manager().reset_job(job.id)
            gs = dict(getattr(job, "gate_state", None) or {})
            if gs.pop("_stoploss", None) is not None:
                job.gate_state = gs        # 重指派才被 ORM 標 dirty
            logger.info("AUDIT stoploss reset job=%s by operator (error→queue retry)", job.id)

    await db.commit()
    # G-14：commit 後屬性被 expire，_job_row 讀 created_at 等會觸發 async lazy load →
    # MissingGreenlet 500（DB 其實已更新、UI 卻報失敗）。refresh 一次補齊。
    await db.refresh(job)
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
                "meta": a.meta or {},        # G-13：縮圖角標顯示 score/role/family
            }
            for a in assets
        ]
    }


# ── 媒體預覽（Part 1：串流 serve storage 原檔；FileResponse 原生 Range/206）────────
# D-C：用 API + 權限驗證（非 StaticFiles 直掛 storage），可控、與 retention 一致。

_MEDIA_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".gif": "image/gif",
    ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
    ".mp3": "audio/mpeg", ".aac": "audio/aac", ".wav": "audio/wav",
    ".flac": "audio/flac", ".ogg": "audio/ogg", ".m4a": "audio/mp4",
    ".json": "application/json", ".txt": "text/plain; charset=utf-8",
}
# ready/ 下允許 serve 的檔名白名單（packaging 產物；防 {name} 路徑遍歷）
_READY_WHITELIST = {"final.mp4", "cover.jpg", "cover.png", "copy.json"}


def _media_type(path: str) -> str:
    return _MEDIA_TYPES.get(os.path.splitext(path)[1].lower(), "application/octet-stream")


def _resolve_under(base_dir: str, target: str) -> Tuple[bool, str]:
    """回 (是否在 base_dir 之下, realpath)。防 `..` 路徑遍歷（D-C 安全要求）。"""
    base_r = os.path.realpath(base_dir)
    target_r = os.path.realpath(target)
    ok = target_r == base_r or target_r.startswith(base_r + os.sep)
    return ok, target_r


@router.get("/{job_id}/assets/{asset_id}/media")
async def get_asset_media(
    job_id: str, asset_id: str, db: AsyncSession = Depends(get_db)
):
    """串流該 asset 的媒體檔。驗歸屬（asset 屬於 job）+ 防遍歷 + retention 已清回 404。"""
    job = await _get_job_or_404(job_id, db)
    asset = (await db.execute(
        select(Asset).where(Asset.id == asset_id, Asset.job_id == job_id)
    )).scalar_one_or_none()
    if not asset:
        raise HTTPException(status_code=404, detail={
            "error": "not_found", "message": "素材不存在或不屬於此任務"})
    # 防遍歷：真實路徑須落在該 job 的 project_dir 之下（涵蓋多儲存庫，D-035）
    ok, real = _resolve_under(job.project_dir, asset.path)
    if not ok:
        raise HTTPException(status_code=404, detail={"error": "not_found"})
    if not os.path.isfile(real):
        raise HTTPException(status_code=404, detail={
            "error": "media_gone", "message": "媒體已過保留期清理"})
    return FileResponse(real, media_type=_media_type(real))


@router.get("/{job_id}/ready/{name}")
async def get_ready_media(
    job_id: str, name: str, db: AsyncSession = Depends(get_db)
):
    """串流 ready/ 下的成品（final.mp4 / cover.jpg / copy.json）。name 走白名單。"""
    job = await _get_job_or_404(job_id, db)
    if name not in _READY_WHITELIST:
        raise HTTPException(status_code=404, detail={
            "error": "not_found", "message": "檔名不允許"})
    ready_dir = os.path.join(job.project_dir, "ready")
    ok, real = _resolve_under(ready_dir, os.path.join(ready_dir, name))
    if not ok:
        raise HTTPException(status_code=404, detail={"error": "not_found"})
    if not os.path.isfile(real):
        raise HTTPException(status_code=404, detail={
            "error": "media_gone", "message": "媒體不存在或已過保留期"})
    return FileResponse(real, media_type=_media_type(real))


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


# ── 互動重生 / 設為冠軍（P2 / FR-071 互動重生）─────────────────────────────────
# 操作者在 Dashboard 按「重生此張」「設為冠軍」用。重生走 gpu_interactive（互動級即使
# 尖峰也允許，不過 can_run），背景執行、端點立即回 202；不與主迴圈搶同一 render 中 job。

_REGEN_ALLOWED = ("awaiting", "error", "ready")


async def _regen_worker(job_id: str, old_asset_id: str, new_asset_id: str):
    """背景：重生單張圖 → 新 Asset(candidate)、舊 Asset is_rejected=True。獨立 DB session。"""
    from orchestrator.models.session import AsyncSessionLocal
    from orchestrator.resources import get_governor
    from orchestrator.routing import RoutingError, resolve_route
    from orchestrator.clients.comfy import get_comfy_client
    from orchestrator.services.video import _build_prompt_overrides, DEFAULT_NEGATIVE
    import random as _random

    async with AsyncSessionLocal() as db:
        try:
            job = (await db.execute(select(VideoJob).where(VideoJob.id == job_id))).scalar_one_or_none()
            old = (await db.execute(select(Asset).where(Asset.id == old_asset_id))).scalar_one_or_none()
            if not job or not old:
                return
            try:
                route = await resolve_route("image", db)
            except RoutingError as e:
                logger.warning("regen: routing 失敗 job=%s: %s", job_id, e)
                return
            meta = dict(old.meta or {})
            positive = meta.get("positive") or ""
            negative = meta.get("negative") or DEFAULT_NEGATIVE
            seed = _random.randint(0, 2**31 - 1)
            overrides = _build_prompt_overrides(route["workflow_json"], positive, seed, negative=negative)
            candidates_dir = os.path.join(job.project_dir, "candidates")
            comfy = get_comfy_client()
            governor = get_governor()
            async with governor.acquire("gpu_interactive", job_id, timeout_secs=600.0):
                paths = await comfy.submit_and_fetch(
                    route["endpoint"], route["workflow_json"], overrides, candidates_dir
                )
            if not paths:
                logger.warning("regen: 無產出 job=%s", job_id)
                return
            db.add(Asset(
                id=new_asset_id, job_id=job_id, type=old.type,
                variant_index=old.variant_index, path=paths[0],
                is_winner=False, status="candidate",
                meta={**meta, "positive": positive, "negative": negative,
                      "seed": seed, "role": meta.get("role", "clip"), "regenerated_from": old_asset_id},
            ))
            old.is_rejected = True
            await db.commit()
            logger.info("regen done job=%s new_asset=%s", job_id, new_asset_id)
        except Exception:
            logger.exception("regen worker 失敗 job=%s", job_id)


@router.post("/{job_id}/assets/{asset_id}/regenerate", status_code=202)
async def regenerate_asset(
    job_id: str, asset_id: str, db: AsyncSession = Depends(get_db)
):
    """互動重生此張（背景 gpu_interactive）。render 中的 job 拒 409，避免與主迴圈搶。"""
    import asyncio
    import uuid as _uuid
    job = await _get_job_or_404(job_id, db)
    asset = (await db.execute(
        select(Asset).where(Asset.id == asset_id, Asset.job_id == job_id)
    )).scalar_one_or_none()
    if not asset:
        raise HTTPException(status_code=404, detail={
            "error": "not_found", "message": "素材不存在或不屬於此任務"})
    if job.status not in _REGEN_ALLOWED:
        raise HTTPException(status_code=409, detail={
            "error": "conflict", "message": f"任務狀態 {job.status} 不可互動重生（render 中請稍候）"})

    new_id = str(_uuid.uuid4())
    asyncio.create_task(_regen_worker(job_id, asset_id, new_id))
    return {"data": {"asset_id_new": new_id, "status": "rendering"}}


@router.post("/{job_id}/assets/{asset_id}/select")
async def select_asset(
    job_id: str, asset_id: str, db: AsyncSession = Depends(get_db)
):
    """手動設冠軍：該 asset is_winner=True/selected，同 job 同 type 其他清 winner。

    不自動放行 gate（img pending 仍需按「通過」）。
    """
    await _get_job_or_404(job_id, db)
    asset = (await db.execute(
        select(Asset).where(Asset.id == asset_id, Asset.job_id == job_id)
    )).scalar_one_or_none()
    if not asset:
        raise HTTPException(status_code=404, detail={
            "error": "not_found", "message": "素材不存在或不屬於此任務"})

    await db.execute(
        update(Asset).where(Asset.job_id == job_id, Asset.type == asset.type)
        .values(is_winner=False)
    )
    asset.is_winner = True
    asset.is_rejected = False
    asset.status = "selected"
    await db.commit()
    return {"data": {"id": asset_id, "is_winner": True, "status": "selected"}}


# ── 字卡編輯 / 重組（S-027 / P6 / D3 A 案）──────────────────────────────────────

class CaptionsUpdate(BaseModel):
    intro: Optional[str] = None
    outro: Optional[str] = None


@router.get("/{job_id}/captions")
async def get_captions(job_id: str, db: AsyncSession = Depends(get_db)):
    """回字卡現值 `captions` 與解析後預設 `resolved`（進度頁字卡卡片；G-06）。

    無 DNA → 404。前端顯示：現值填 `captions.*`，placeholder 用 `resolved.*`。
    """
    from orchestrator.models.db import DnaScript
    from orchestrator.services.captions import resolve_captions
    job = await _get_job_or_404(job_id, db)
    dna = (await db.execute(
        select(DnaScript).where(DnaScript.job_id == job_id)
    )).scalar_one_or_none()
    if not dna:
        raise HTTPException(status_code=404, detail={
            "error": "not_found", "message": "此任務尚無 DNA（字卡待生成後可編）"})
    return {"data": {"captions": dna.captions or {},
                     "resolved": resolve_captions(dna.captions, job.title)}}


@router.patch("/{job_id}/captions")
async def update_captions(
    job_id: str, body: CaptionsUpdate, db: AsyncSession = Depends(get_db)
):
    """覆寫 DnaScript.captions（進度頁字卡兩欄儲存）。"""
    from orchestrator.models.db import DnaScript
    await _get_job_or_404(job_id, db)
    dna = (await db.execute(
        select(DnaScript).where(DnaScript.job_id == job_id)
    )).scalar_one_or_none()
    if not dna:
        raise HTTPException(status_code=404, detail={
            "error": "not_found", "message": "此任務尚無 DNA（字卡待生成後可編）"})
    caps = dict(dna.captions or {})
    if body.intro is not None:
        caps["intro"] = body.intro
    if body.outro is not None:
        caps["outro"] = body.outro
    dna.captions = caps
    await db.commit()
    return {"data": {"captions": caps}}


_CAPTIONS_REBUILD_ALLOWED = ("awaiting", "ready", "error")


async def _rebuild_worker(job_id: str, prev_status: str):
    """背景：字卡重組→重混音→重打包（cpu_light，不重生內容；G-09）。獨立 DB session。

    完成後把暫時的 render 鎖狀態還原成 prev_status，供操作者再次重組或標上傳。
    """
    from orchestrator.models.session import AsyncSessionLocal
    from orchestrator.resources import get_governor
    from orchestrator.services.captions import rebuild_with_captions

    async with AsyncSessionLocal() as db:
        job = (await db.execute(
            select(VideoJob).where(VideoJob.id == job_id)
        )).scalar_one_or_none()
        if not job:
            return
        try:
            governor = get_governor()
            async with governor.acquire("cpu_light", job_id, timeout_secs=1800.0):
                ok = await rebuild_with_captions(job, db)
            if not ok:
                logger.warning("rebuild worker: rebuild_with_captions 回 False job=%s", job_id)
        except Exception:
            logger.exception("rebuild worker 失敗 job=%s", job_id)
        finally:
            # 還原 render 鎖（重新取 job，避免前面例外後 session 狀態不明）
            j2 = (await db.execute(
                select(VideoJob).where(VideoJob.id == job_id)
            )).scalar_one_or_none()
            if j2 is not None and j2.status == "render":
                j2.status = prev_status
                await db.commit()


@router.post("/{job_id}/captions/rebuild", status_code=202)
async def rebuild_captions(job_id: str, db: AsyncSession = Depends(get_db)):
    """字卡重組（背景 cpu_light，不重生內容；G-09/D3）。

    60 分鐘片重編碼原本同步 await 會 HTTP 逾時、且未過 governor、每跑一次多一筆
    cover winner 並重發通知。改為：立即回 202 + 背景 worker，render 中/重複呼叫回 409。
    """
    job = await _get_job_or_404(job_id, db)
    if job.status not in _CAPTIONS_REBUILD_ALLOWED:
        raise HTTPException(status_code=409, detail={
            "error": "conflict", "message": f"任務狀態 {job.status} 不可重組字卡（render 中請稍候）"})
    import asyncio
    prev_status = job.status
    job.status = "render"          # 上鎖：render 中→重複呼叫落入 409
    await db.commit()
    asyncio.create_task(_rebuild_worker(job_id, prev_status))
    return {"data": {"id": job_id, "status": "rendering"}}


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
