"""
S-012：選材 → 趨勢分析 → DNA 腳本（FR-020/021/022）

Stage 0 — run_selection_stage:
    v1 簡化：從 system_kv 讀關鍵字清單（無則用 fallback）作為「已蒐集的 metadata」，
    交給「趨勢分析師」角色輸出 source_analysis JSON，
    建立 DnaScript row 並關聯 video_job。
    介面已預留：換成真實爬取資料只需改 _load_keywords 的資料來源，service 邏輯不動。

Stage 1 — run_dna_stage:
    「製作人」角色讀取 source_analysis → 輸出完整 DNA 腳本 JSON，
    寫入 DnaScript 各欄位。
"""
import json
import logging
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.clients.llm import get_llm_client
from orchestrator.models.db import DnaScript, VideoJob
from orchestrator.utils import parse_llm_json

logger = logging.getLogger(__name__)

# v1 fallback 關鍵字；可由 system_kv key='trend_keywords'（JSON array）覆寫
_FALLBACK_KEYWORDS: list[str] = [
    "lofi hip hop study music 2 hours",
    "cafe jazz relaxing piano background",
    "ambient sleep music long version",
    "focus work music no lyrics",
    "peaceful nature sounds with piano",
]


async def _load_keywords(db: AsyncSession) -> list[str]:
    """讀取趨勢關鍵字；找不到設定則用 fallback。"""
    from orchestrator.system_kv import get_json
    try:
        kws = await get_json(db, "trend_keywords", None)
        if isinstance(kws, list) and kws:
            return kws
    except Exception as e:
        logger.warning("Failed to read trend_keywords from system_kv: %s", e)
    return _FALLBACK_KEYWORDS


async def run_selection_stage(job: VideoJob, db: AsyncSession) -> bool:
    """
    Stage 0：趨勢分析 → 建 DnaScript row（source_analysis）

    失敗時回 False（讓狀態機標 error）。
    """
    keywords = await _load_keywords(db)
    keyword_text = "\n".join(f"- {kw}" for kw in keywords)

    messages = [{
        "role": "user",
        "content": (
            "以下是目前 YouTube 長版背景音樂的熱搜關鍵字清單，"
            "請分析趨勢並輸出結構化報告：\n\n" + keyword_text
        ),
    }]

    llm = get_llm_client()
    try:
        raw = await llm.chat("趨勢分析師", messages, db=db)
    except Exception as e:
        logger.error("S-012 selection: LLM call failed for job %s: %s", job.id, e)
        return False

    source_analysis = parse_llm_json(raw, fallback={
        "top_genres": ["lo-fi", "cafe jazz"],
        "summary": raw[:300],
    })

    # 建立或更新 DnaScript row
    dna = (await db.execute(
        select(DnaScript).where(DnaScript.job_id == job.id)
    )).scalar_one_or_none()

    if dna is None:
        dna = DnaScript(
            id=str(uuid.uuid4()),
            job_id=job.id,
            source_analysis=source_analysis,
        )
        db.add(dna)
    else:
        dna.source_analysis = source_analysis

    await db.commit()
    await db.refresh(dna)

    # 關聯回 job
    job.dna_script_id = dna.id
    await db.commit()

    logger.info("S-012 selection done: job=%s dna_id=%s genres=%s",
                job.id, dna.id,
                source_analysis.get("top_genres", []))
    return True


async def run_dna_stage(job: VideoJob, db: AsyncSession) -> bool:
    """
    Stage 1：製作人 → 完整 DNA 腳本

    失敗時回 False。
    """
    dna = (await db.execute(
        select(DnaScript).where(DnaScript.job_id == job.id)
    )).scalar_one_or_none()

    if not dna:
        logger.error("S-012 DNA: no DnaScript row for job %s", job.id)
        return False

    src_json = json.dumps(dna.source_analysis or {}, ensure_ascii=False, indent=2)
    messages = [{
        "role": "user",
        "content": (
            f"趨勢分析結果：\n\n{src_json}\n\n"
            f"請為一支 {job.length_target_min} 分鐘的長版背景音樂影片（主題提示：{job.title}）"
            "產出完整的 DNA 腳本（JSON 格式）。"
        ),
    }]

    llm = get_llm_client()
    try:
        raw = await llm.chat("製作人", messages, db=db)
    except Exception as e:
        logger.error("S-012 DNA: LLM call failed for job %s: %s", job.id, e)
        return False

    d = parse_llm_json(raw, fallback=None)
    if not d:
        logger.error("S-012 DNA: JSON parse failed for job %s, raw=%r", job.id, raw[:400])
        return False

    dna.key = d.get("key")
    raw_bpm = d.get("bpm")
    try:
        dna.bpm = int(raw_bpm) if raw_bpm is not None else None
    except (ValueError, TypeError):
        dna.bpm = None
    dna.instruments = d.get("instruments")
    dna.mood = d.get("mood")
    dna.references = d.get("references")
    dna.visual_style = d.get("visual_style")
    dna.captions = d.get("captions")
    dna.copy_framework = d.get("copy_framework")
    dna.atmosphere_to_dynamics = d.get("atmosphere_to_dynamics")

    await db.commit()
    logger.info("S-012 DNA done: job=%s mood=%r bpm=%s key=%s",
                job.id, dna.mood, dna.bpm, dna.key)
    return True
