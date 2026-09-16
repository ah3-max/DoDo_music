"""
S-027 字卡重組（P6 / D3 A 案 / FR-034）。

rebuild_with_captions：以原始循環 clip（run_video_stage 存的 meta.role='clip'）重跑
影片組裝 → 重混音 → 重打包，覆寫 ready/。不重生內容（cpu_light），只重新打包。

D3 A 案：captions 缺漏時給預設 {intro: job.title, outro: "Thanks for listening"}，
不再靜默跳過。
"""
import logging
import os

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.models.db import Asset, DnaScript, VideoJob

logger = logging.getLogger(__name__)

DEFAULT_OUTRO = "Thanks for listening"


def resolve_captions(captions, job_title: str) -> dict:
    """D3 A 案：缺片頭→任務標題、缺片尾→固定致謝。"""
    c = captions or {}
    intro = (c.get("intro") or "").strip() or job_title
    outro = (c.get("outro") or "").strip() or DEFAULT_OUTRO
    return {"intro": intro, "outro": outro}


async def rebuild_with_captions(job: VideoJob, db: AsyncSession) -> bool:
    """以原始 clip 重組字卡 → 重混音 → 重打包，覆寫 ready/。"""
    from orchestrator.services.video import _assemble_video
    from orchestrator.services.music import _mix_audio_video
    from orchestrator.services.packaging import run_package_stage

    clip = (await db.execute(
        select(Asset).where(
            Asset.job_id == job.id, Asset.type == "video",
        )
    )).scalars().all()
    raw_clip = next((a for a in clip if (a.meta or {}).get("role") == "clip"), None)
    if not raw_clip or not os.path.exists(raw_clip.path):
        logger.error("captions rebuild: 無原始 clip job=%s（需 P2 起產生）", job.id)
        return False

    dna = (await db.execute(
        select(DnaScript).where(DnaScript.job_id == job.id)
    )).scalar_one_or_none()
    caps = resolve_captions(dna.captions if dna else None, job.title)

    selected_dir = os.path.join(job.project_dir, "selected")
    os.makedirs(selected_dir, exist_ok=True)
    target_secs = job.length_target_min * 60
    base_video = os.path.join(selected_dir, "base_video.mp4")

    ok = await _assemble_video(
        raw_clip.path, target_secs, base_video,
        intro_text=caps["intro"], outro_text=caps["outro"],
    )
    if not ok:
        return False

    # 有音樂則重混音成最終成片；否則直接用 base_video 當成片
    music_full = os.path.join(selected_dir, "music_full.aac")
    final_video = base_video
    if os.path.exists(music_full):
        final_with_music = os.path.join(selected_dir, "final_with_music.mp4")
        if await _mix_audio_video(base_video, music_full, final_with_music):
            final_video = final_with_music

    # 指向新成片為 video winner
    winners = (await db.execute(
        select(Asset).where(
            Asset.job_id == job.id, Asset.type == "video",
            Asset.is_winner.is_(True),
        )
    )).scalars().all()
    for w in winners:
        w.is_winner = False
        w.status = "candidate"
    import uuid as _uuid
    db.add(Asset(
        id=str(_uuid.uuid4()), job_id=job.id, type="video", variant_index=2,
        path=final_video, is_winner=True, status="selected",
        meta={"role": "final", "rebuilt": True},
    ))
    await db.commit()

    # 重打包覆寫 ready/（G-09：不重發「待上傳」通知、cover winner 由 package 內去重）
    return await run_package_stage(job, db, notify=False)
