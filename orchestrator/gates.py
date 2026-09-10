"""
Gate 引擎（S-024 / D-021 / FR-012）

三模式：off（直接放行）/ manual（暫停等人工審批）/ auto（依規則自動判定）。

職責分工（政策／IO 分離，D-040 單一判定入口）：
  - 政策（純函式）：`statemachine.decide_after_stage(completed_stage, gate_mode, auto_verdict)`
    是「給定階段＋模式＋auto 判定 → 下一步」的**唯一**決策來源。
  - auto 判定 IO：本檔 `evaluate_auto_gate` 讀產物/QC，回 'pass' / 'reject'。
  - 套用 IO（設 awaiting / 退回 / 停損）：`statemachine.advance_job`。
  生產路徑只走 advance_job → 兩者共用 decide_after_stage，不留第二份語意。

fail-closed（G3 / D2）：auto 判定依據拿不到或例外時一律回 'reject'，絕不誤放。
"""
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.models.db import Asset, DnaScript, QcResult
from orchestrator.system_kv import DEFAULT_GATES, get_json, get_qc_thresholds

logger = logging.getLogger(__name__)

GATE_KEYS = ("dna", "img", "music", "upload")

# auto 退回重做時，計入哪個停損迴圈（落差②）。
#   img  → selection（選圖迴圈）
#   music→ qc（gate verdict 讀 QcResult，退回＝QC 驅動的重做；nurturing 是 music.py 內部育成迴圈，不在 gate 邊界計數）
#   dna  → 無對應 loop_type（StoplossConfig enum 僅 selection/nurturing/qc）→ 跳過停損（見 dev-log TODO）
#   upload→ 永遠 manual，不進 auto
GATE_LOOP = {"img": "selection", "music": "qc"}

# music auto 判定的數值門檻改由 system_kv 'qc_thresholds' 單一來源提供（P1）；
# 舊 DEVIATION_MAX 常數已移除，避免第二份門檻漂移（見 DEFAULT_QC_THRESHOLDS）。


async def get_gate_modes(db: AsyncSession) -> dict:
    """讀取目前各關的模式（off / manual / auto）。"""
    return await get_json(db, "gates", DEFAULT_GATES)


async def evaluate_auto_gate(gate: str, job, db: AsyncSession) -> str:
    """
    auto 模式下讀產物/QC，回 'pass' / 'reject'。

    fail-closed（G3 / D2）：任何判定依據取不到或例外 → 回 'reject'（不可 fail-open）。
    各關依據以**現有欄位**為準（分數門檻待 Asset 加欄，範圍外）：
      - dna  ：DnaScript 的 visual_style / atmosphere_to_dynamics / captions 皆非空 → pass。
      - img  ：存在 Asset(type='image', is_winner=True) 冠軍 → pass。
      - music：對應 QcResult.passed=True 且 deviation_from_anchor ≤ DEVIATION_MAX → pass；
               deviation_from_anchor 或 lufs 為 None（QC 未產出，lufs 待 S-022）→ fail-closed reject。
      - upload：永不進 auto（config 已鎖 manual）；保險起見回 reject。
    """
    try:
        if gate == "dna":
            return await _eval_dna(job, db)
        if gate == "img":
            return await _eval_img(job, db)
        if gate == "music":
            return await _eval_music(job, db)
        # upload 或未知關：auto 不應抵達此處，fail-closed。
        logger.warning("evaluate_auto_gate: gate %r 不支援 auto，fail-closed reject (job %s)",
                       gate, getattr(job, "id", "?"))
        return "reject"
    except Exception:
        logger.warning("evaluate_auto_gate: gate %r job %s 判定例外 → fail-closed reject",
                       gate, getattr(job, "id", "?"), exc_info=True)
        return "reject"


async def _eval_dna(job, db: AsyncSession) -> str:
    dna = (await db.execute(
        select(DnaScript).where(DnaScript.job_id == job.id)
    )).scalar_one_or_none()
    if dna is None:
        logger.warning("auto gate dna: job %s 無 DnaScript → reject", job.id)
        return "reject"
    if dna.visual_style and dna.atmosphere_to_dynamics and dna.captions:
        return "pass"
    logger.info("auto gate dna: job %s DNA 必要欄位缺失 → reject", job.id)
    return "reject"


async def _eval_img(job, db: AsyncSession) -> str:
    winner = (await db.execute(
        select(Asset).where(
            Asset.job_id == job.id,
            Asset.type == "image",
            Asset.is_winner.is_(True),
        )
    )).scalars().first()
    if winner is not None:
        return "pass"
    logger.info("auto gate img: job %s 無 is_winner 冠軍圖 → reject", job.id)
    return "reject"


async def _eval_music(job, db: AsyncSession) -> str:
    # 判定對象＝該 job 的**錨點**（Asset.is_winner）QcResult，避免功能段 QC 蓋掉判定
    # （P1：功能段也會產 QcResult，若取「最新一筆任意 music QC」會誤判）。
    qc = (await db.execute(
        select(QcResult)
        .join(Asset, Asset.qc_result_id == QcResult.id)
        .where(Asset.job_id == job.id, Asset.type == "music", Asset.is_winner.is_(True))
        .order_by(QcResult.created_at.desc())
    )).scalars().first()
    if qc is None:
        logger.warning("auto gate music: job %s 無錨點 QcResult → fail-closed reject", job.id)
        return "reject"
    # QC 未產出關鍵指標（deviation / lufs）→ 不可誤放
    if qc.deviation_from_anchor is None or qc.lufs is None:
        logger.warning("auto gate music: job %s QC 指標未產出 (deviation=%r lufs=%r) → fail-closed reject",
                       job.id, qc.deviation_from_anchor, qc.lufs)
        return "reject"
    th = await get_qc_thresholds(db)
    dev_ok = qc.deviation_from_anchor <= th["deviation_max"]
    lufs_ok = th["lufs_min"] <= qc.lufs <= th["lufs_max"]
    if qc.passed and dev_ok and lufs_ok:
        return "pass"
    logger.info("auto gate music: job %s 不合格 (passed=%s dev=%.3f lufs=%.1f) → reject",
                job.id, qc.passed, qc.deviation_from_anchor, qc.lufs)
    return "reject"
