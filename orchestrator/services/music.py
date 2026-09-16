"""
S-015：run_music_stage（前半）— 音樂 DNA 文檔 + 候選生成 + 錨點選定
S-016：run_music_stage（後半）— 素材家族 + 音樂編排 + 音影合成

兩個 story 合為 stage 4 的單一 handler，以「一次通」的方式跑完。

流程：
  1. 讀 DNA，製作人 LLM → 音樂 DNA 文檔（music_dna JSON）
  2. 路由取音樂 workflow + endpoint
  3. 生 3 個候選 clips
  4. librosa QC 每個候選；第一個通過者為錨點
  5. 由錨點 + 同源 DNA 再生 2 個功能段（進場/收尾）→ v1 直接用相同 workflow
  6. ffmpeg concat 段落（直切）補滿 target_secs
  7. 取 stage 3 的底片（base_video），ffmpeg 混音成片
  8. 寫 Asset

注意：
  - 歌間硬切（D-011），無淡化。
  - 主旋律段（錨點）重用不限（D-024）；功能段不超過 4 次。
  - v1 段落數少；完整素材家族在 S-023。
"""
import copy
import json
import logging
import math
import os
import random
import tempfile
import uuid
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.clients.comfy import get_comfy_client
from orchestrator.clients.llm import get_llm_client
from orchestrator.models.db import Asset, DnaScript, QcResult, VideoJob
from orchestrator.qc.audio import run_audio_qc
from orchestrator.routing import RoutingError, resolve_route
from orchestrator.services.arrangement import plan_arrangement, plan_two_pieces
from orchestrator.stoploss import StoplossExceeded, get_stoploss_manager
from orchestrator.system_kv import get_qc_thresholds
from orchestrator.utils import parse_llm_json, run_ffmpeg, run_ffprobe

logger = logging.getLogger(__name__)

MUSIC_CANDIDATES = 3
MAX_FUNC_SEGMENT_REPEATS = 4   # D-024：功能段重用上限

_NOTE_NAMES = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']


def _key_consistency(parent_key, member_key) -> float:
    """兩調一致性：相同=1、五度圈相鄰（相差完全四/五度=5/7 半音）=0.5、其他=0。

    key 取不到（None）→ 0（保守，家族不一致）。
    """
    if not parent_key or not member_key:
        return 0.0
    try:
        pi = _NOTE_NAMES.index(parent_key)
        mi = _NOTE_NAMES.index(member_key)
    except ValueError:
        return 0.0
    d = abs(pi - mi) % 12
    d = min(d, 12 - d)
    if d == 0:
        return 1.0
    if d in (5, 7):     # 五度圈相鄰
        return 0.5
    return 0.0


def family_consistency(parent_qc, members_qc: list) -> float:
    """家族一致性 0~1（純函式，D6）。

    = (1 - mean(members 對 parent 的 BPM deviation)) × 平均 key 一致比例。
    members_qc 內 None 代表該成員生成/QC 失敗（key 計 0、不計 deviation）；
    全失敗 → 0。deviation 資訊全缺 → 只剩 key 比例（deviation 視為最差 1.0）。
    """
    if not members_qc:
        return 0.0
    key_scores = []
    devs = []
    for m in members_qc:
        if m is None:
            key_scores.append(0.0)
            continue
        key_scores.append(_key_consistency(parent_qc.key, m.key))
        if m.deviation_from_anchor is not None:
            devs.append(m.deviation_from_anchor)
    key_ratio = sum(key_scores) / len(key_scores)
    mean_dev = (sum(devs) / len(devs)) if devs else 1.0
    dev_term = max(0.0, 1.0 - mean_dev)
    return max(0.0, min(1.0, dev_term * key_ratio))


async def run_music_stage(job: VideoJob, db: AsyncSession) -> bool:
    """Stage 4：S-015 + S-016 合併執行。"""

    # ── 1. 讀 DNA ─────────────────────────────────────────────
    dna = (await db.execute(
        select(DnaScript).where(DnaScript.job_id == job.id)
    )).scalar_one_or_none()
    if not dna:
        logger.error("S-015: no DNA for job %s", job.id)
        return False

    # ── 2. 音樂 DNA 文檔（製作人）──────────────────────────────
    music_dna = await _build_music_dna(dna, db)

    # ── 3. 路由 ───────────────────────────────────────────────
    try:
        route = await resolve_route("music", db)
    except RoutingError as e:
        logger.error("S-015: routing error for job %s: %s", job.id, e)
        return False

    candidates_dir = os.path.join(job.project_dir, "candidates")
    os.makedirs(candidates_dir, exist_ok=True)
    comfy = get_comfy_client()
    music_prompt = _music_dna_to_prompt(music_dna)
    thresholds = await get_qc_thresholds(db)

    # stage 進入時清「帶 scope 的子額度」（功能段 qc、育成 nurture），以「一次 stage
    # 執行」為單位（Q4/G-01/G-03）；不清 gate 退回的累計計數（`job:qc` 等）。
    stoploss = get_stoploss_manager()
    stoploss.reset_scoped(job.id)

    # ── 4. 生候選 + QC ─────────────────────────────────────────
    cand_list: list[tuple[Asset, QcResult]] = []
    for i in range(MUSIC_CANDIDATES):
        seed = _new_seed()
        overrides = _build_music_overrides(route["workflow_json"], music_prompt, music_dna)
        _merge_overrides(overrides, _seed_overrides(route["workflow_json"], seed))
        try:
            paths = await comfy.submit_and_fetch(
                route["endpoint"], route["workflow_json"], overrides, candidates_dir
            )
        except Exception as e:
            logger.warning("S-015: candidate %d gen failed for job %s: %s", i, job.id, e)
            continue

        for path in paths:
            qc_data = await run_audio_qc(path, thresholds=thresholds)
            qc = QcResult(id=str(uuid.uuid4()), **qc_data)
            db.add(qc)
            await db.flush()

            asset = Asset(
                id=str(uuid.uuid4()),
                job_id=job.id,
                type="music",
                variant_index=i,
                path=path,
                is_winner=False,
                qc_result_id=qc.id,
                status="candidate",
                meta={"role": "candidate", "round": i, "seed": seed},
            )
            db.add(asset)
            await db.flush()
            cand_list.append((asset, qc))

    # ── 4b. 育成選錨點（S-021）：入圍候選各生變奏+延伸算家族一致性 ─────────────
    anchor_asset, anchor_qc = await _select_anchor_by_nurture(
        cand_list, music_dna, route, comfy, candidates_dir, thresholds, job, db, stoploss,
    )
    if anchor_asset is None:
        await db.commit()
        logger.error("S-015: no QC-passing candidate for job %s", job.id)
        return False

    anchor_path = anchor_asset.path
    anchor_bpm = anchor_qc.bpm
    anchor_asset.is_winner = True
    anchor_asset.status = "selected"
    # 錨點自身對「自己」偏離 0：補寫讓 music auto gate 讀到完整指標（否則 deviation=None → fail-closed）
    anchor_qc.deviation_from_anchor = 0.0
    await db.commit()
    logger.info("S-015 done: job=%s anchor=%s bpm=%.1f", job.id, anchor_path, anchor_bpm or 0)

    # ── 5. 功能段：進場 + 收尾（跑 QC，不合格則重生，受 qc 停損）───────────────
    intro_path = await _gen_functional_segment_qc(
        "intro", music_dna, route, comfy, candidates_dir,
        anchor_bpm, thresholds, job, db, stoploss,
    )
    outro_path = await _gen_functional_segment_qc(
        "outro", music_dna, route, comfy, candidates_dir,
        anchor_bpm, thresholds, job, db, stoploss,
    )

    # ── 5b. 對比段（breakdown）+ 蒐集家族素材（S-023）────────────────────────
    contrast_path = await _gen_functional_segment_qc(
        "contrast", music_dna, route, comfy, candidates_dir,
        anchor_bpm, thresholds, job, db, stoploss,
    )
    family = await _collect_family(job, anchor_asset.id, db)

    # ── 6. 音樂編排：完整素材家族 → plan_arrangement → 響度標準化 ──────────────
    target_secs = job.length_target_min * 60
    music_dir = os.path.join(job.project_dir, "selected")
    os.makedirs(music_dir, exist_ok=True)
    full_music_path = os.path.join(music_dir, "music_full.aac")

    segment_paths = {"main": anchor_path}
    if intro_path:
        segment_paths["intro"] = intro_path
    if outro_path:
        segment_paths["outro"] = outro_path
    if contrast_path:
        segment_paths["contrast"] = contrast_path
    if family.get("variation"):
        segment_paths["variation"] = family["variation"]
    if family.get("extension"):
        segment_paths["extension"] = family["extension"]

    ok = await _arrange_family(segment_paths, target_secs, full_music_path)
    if not ok:
        logger.error("S-016: music arrangement failed for job %s", job.id)
        return False

    # ── 7. 音影合成 ───────────────────────────────────────────
    base_video = (await db.execute(
        select(Asset).where(
            Asset.job_id == job.id,
            Asset.type == "video",
            Asset.is_winner.is_(True),
        )
    )).scalar_one_or_none()

    if not base_video:
        logger.error("S-016: no base video asset for job %s", job.id)
        return False

    final_dir = os.path.join(job.project_dir, "selected")
    final_path = os.path.join(final_dir, "final_with_music.mp4")

    ok = await _mix_audio_video(base_video.path, full_music_path, final_path)
    if not ok:
        logger.error("S-016: audio/video mix failed for job %s", job.id)
        return False

    # 舊底片改為 candidate；新成片標為 winner
    base_video.is_winner = False
    base_video.status = "candidate"
    db.add(Asset(
        id=str(uuid.uuid4()),
        job_id=job.id,
        type="video",
        variant_index=1,
        path=final_path,
        is_winner=True,
        status="selected",
    ))
    await db.commit()
    logger.info("S-016 done: job=%s final=%s", job.id, final_path)
    return True


# ─────────────────────────────────────────────────
# 內部 helpers
# ─────────────────────────────────────────────────

async def _build_music_dna(dna: DnaScript, db: AsyncSession) -> dict:
    """製作人 LLM：影片 DNA → 音樂 DNA 文檔。"""
    src = json.dumps({
        "key": dna.key, "bpm": dna.bpm, "instruments": dna.instruments,
        "mood": dna.mood, "atmosphere_to_dynamics": dna.atmosphere_to_dynamics,
    }, ensure_ascii=False, indent=2)

    messages = [{
        "role": "user",
        "content": (
            f"以下是影片 DNA 資訊：\n\n{src}\n\n"
            "請細化為音樂製作文檔，包含：\n"
            "melody（旋律描述）、timbre（音色）、dynamics（強弱）、"
            "texture（織體）、form（曲式：intro/main/outro 各段描述）、"
            "instrumentation（詳細配器）、tempo_bpm（精確 BPM）、key（調性）。\n"
            "只輸出 JSON。"
        ),
    }]
    llm = get_llm_client()
    try:
        raw = await llm.chat("製作人", messages, db=db)
        result = parse_llm_json(raw, fallback=None)
        if result:
            return result
    except Exception as e:
        logger.warning("S-015: music DNA LLM failed: %s", e)

    # Fallback：直接使用影片 DNA
    return {
        "key": dna.key or "C major",
        "tempo_bpm": dna.bpm or 72,
        "instrumentation": dna.instruments or ["piano"],
        "mood": dna.mood or "relaxing",
    }


def _flatten_dna_value(x) -> str:
    """把 LLM 回的任意結構攤成一段可讀文字。

    2026-09-14：`_build_music_dna` 的 prompt 要「instrumentation（詳細配器）」，
    模型就回了 [{"instrument": "Warm Electric Piano", "role": "lead"}, ...] 這種 dict 陣列，
    原本的 `", ".join(i)` 直接炸：sequence item 0: expected str instance, dict found
    （J-0017 音樂階段實例）。LLM 的輸出結構本來就會漂，這裡一律防禦性攤平。
    """
    if isinstance(x, dict):
        for k in ("instrument", "name", "title", "type", "value"):
            v = x.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
        return " ".join(str(v) for v in x.values() if isinstance(v, (str, int, float)))
    if isinstance(x, (list, tuple)):
        return ", ".join(_flatten_dna_value(v) for v in x)
    return str(x)


def _music_dna_to_prompt(music_dna: dict) -> str:
    parts = []
    if m := music_dna.get("mood"):
        parts.append(_flatten_dna_value(m))
    if i := music_dna.get("instrumentation"):
        parts.append(_flatten_dna_value(i))
    if k := music_dna.get("key"):
        parts.append(f"{_flatten_dna_value(k)} key")
    if b := music_dna.get("tempo_bpm"):
        parts.append(f"{_flatten_dna_value(b)} BPM")
    if not parts:
        parts = ["relaxing background music"]
    return ", ".join(parts)


# ACE-Step 1.5 keyscale 是受限 COMBO（下拉）：值須在合法清單內，否則 ComfyUI 回
# value_not_in_list、整個 prompt 被擋。清單對齊 ComfyUI comfy_extras/nodes_ace.py：
# root × {major,minor}（quality 小寫）。見 dev-log 2026-06-19 stage4 keyscale。
_ACE_KEYSCALE_ROOTS = ("C", "C#", "Db", "D", "D#", "Eb", "E", "F", "F#", "Gb",
                       "G", "G#", "Ab", "A", "A#", "Bb", "B")
_ACE_KEYSCALES = {f"{r} {q}" for q in ("major", "minor") for r in _ACE_KEYSCALE_ROOTS}


def _normalize_keyscale(key) -> Optional[str]:
    """把 DNA 的調性文字正規化成 ACE 合法 keyscale；無法可靠對應則回 None（留 workflow 預設）。

    DNA 的 key 是 LLM 自由文字（如 'A Minor'/'c major'），ACE keyscale 是固定 COMBO。
    保守正規化（root 首字母大寫、quality 小寫）+ 清單驗證；非標準調式（dorian/縮寫/
    降記號全名等）對應不到就回 None，由呼叫端不塞該欄，避免 value_not_in_list。
    """
    if not key:
        return None
    parts = str(key).strip().split()
    if len(parts) < 2:
        return None
    root, quality = " ".join(parts[:-1]).strip(), parts[-1].lower()
    if quality not in ("major", "minor") or not root:
        return None
    root = root[0].upper() + root[1:]          # 'a'→'A'、'f#'→'F#'
    candidate = f"{root} {quality}"
    return candidate if candidate in _ACE_KEYSCALES else None


def _build_music_overrides(workflow: dict, prompt: str, music_dna: dict | None = None) -> dict:
    """找 music workflow 的文字/條件節點塞值。

    ACE-Step 1.5 為結構化輸入（tags 主提示詞 + bpm/keyscale，欄位名與通用節點不同）；
    其餘 music 模型回退到通用文字節點。換 music 模型且節點名不同時改這裡（D-005，見
    workflows/README 節點契約表）。
    """
    overrides: dict = {}
    dna = music_dna or {}

    # ACE-Step 1.5：主提示詞欄是 tags（非 text），且吃結構化 bpm/keyscale →
    # B 案完整映射 DNA 的 tempo_bpm/key（S-000 Step 4.5/D-042）。keyscale 是受限
    # COMBO，須先正規化+清單驗證，對應不到就不塞（留 workflow 合法預設）。
    ace = [nid for nid, n in workflow.items()
           if n.get("class_type") == "TextEncodeAceStepAudio1.5"]
    if ace:
        inputs: dict = {"tags": prompt}
        if (b := dna.get("tempo_bpm")) is not None:
            inputs["bpm"] = int(round(float(b)))          # ACE bpm 為 INT
        if ks := _normalize_keyscale(dna.get("key")):
            inputs["keyscale"] = ks
        overrides[ace[0]] = {"inputs": inputs}
        return overrides

    # 其他 music workflow：通用文字節點（不同模型節點名稱各異）
    for class_type in ("CLIPTextEncode", "TextInput", "StringInput", "PromptInput"):
        nodes = [nid for nid, n in workflow.items() if n.get("class_type") == class_type]
        if nodes:
            overrides[nodes[0]] = {"inputs": {"text": prompt}}
            break
    return overrides


def _merge_overrides(base: dict, extra: dict) -> dict:
    """把 extra 的 inputs 併進 base（同節點合併 inputs 欄位，不整塊覆蓋）。回傳 base。"""
    for nid, patch in extra.items():
        dst = base.setdefault(nid, {}).setdefault("inputs", {})
        dst.update(patch.get("inputs", {}))
    return base


def _seed_overrides(workflow: dict, seed: int) -> dict:
    """把 seed 塞進 workflow 所有純數值 seed/noise_seed 欄位（ACE 有 TextEncode+KSampler 兩處）。

    2026-09-14（H-2）：ComfyUI 對「完全相同的 workflow」直接回快取（0 秒回同一檔），
    候選/變奏/延伸會全部一樣。改由呼叫端每次給亂數 seed 從根本破快取，且該 seed
    寫進 Asset.meta.seed 供重現——原本靠 comfy._randomize_seeds 在送出前蓋 seed，
    會讓 meta 記的與實際送出的不一致（meta 不可信）。
    """
    ov: dict = {}
    for nid, node in workflow.items():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        for key, val in inputs.items():
            if key.lower() in ("seed", "noise_seed") and isinstance(val, (int, float)):
                ov.setdefault(nid, {"inputs": {}})["inputs"][key] = seed
    return ov


def _new_seed() -> int:
    return random.randint(0, 2 ** 31 - 1)


def _segment_prompt(segment_type: str, music_dna: dict) -> tuple[dict, str]:
    """組出功能段的 DNA 變體與 prompt（進場/收尾/對比段等）。"""
    variation = dict(music_dna)
    prefix = {
        "intro": "gentle opening, ",
        "outro": "gentle closing, ",
        "contrast": "sparse breakdown, fewer instruments, same key and tempo, ",
    }.get(segment_type, "")
    if prefix:
        variation["mood"] = prefix + variation.get("mood", "")
    return variation, _music_dna_to_prompt(variation)


async def _gen_functional_segment_qc(
    segment_type: str,
    music_dna: dict,
    route: dict,
    comfy,
    output_dir: str,
    anchor_bpm: Optional[float],
    thresholds: dict,
    job: VideoJob,
    db: AsyncSession,
    stoploss,
) -> Optional[str]:
    """生成功能段（進場/收尾/對比段），跑 QC；不合格則重生，受 `qc` 停損（D7）。

    - 每次生成結果都存 Asset（`meta.role=segment_type`），落選標 is_rejected=True。
    - 合格（passed 且 deviation ≤ 門檻）→ 回該段路徑。
    - 達 `qc` 停損上限 → raise StoplossExceeded("qc")（狀態機統一接住 → error）。
    - workflow 生成本身失敗（例外）不計入 QC 停損，直接視為該輪不合格續生。
    """
    variation, prompt = _segment_prompt(segment_type, music_dna)
    base_overrides = _build_music_overrides(route["workflow_json"], prompt, variation)
    dev_max = float(thresholds.get("deviation_max", 0.10))

    # 2026-09-14：功能段用主體的 LUFS 下限衡量是錯的標準。
    #   intro/outro 的 prompt 是「gentle opening / gentle closing」、
    #   contrast 更是「sparse breakdown, fewer instruments」——
    #   設計上就該比主體安靜，實測 J-0023 的 contrast 落在 -26.8 / -27.8 LUFS，
    #   低於主體門檻 -24 → passed=False → 重生到 qc 停損（失敗 log 裡 dev 只有
    #   0.04/0.08 其實早就合格，卡的一直是響度）。
    #   編排階段本來就有響度標準化會把各段拉平，這裡放寬才合理。
    #   放寬幅度讀 thresholds["segment_lufs_offset"]（system_kv 單一來源，H-5/
    #   2026-09-14；原寫死 -8.0，違反「門檻不留兩份」）。
    seg_offset = float(thresholds.get("segment_lufs_offset", -8.0))
    seg_thresholds = dict(thresholds)
    seg_thresholds["lufs_min"] = float(thresholds.get("lufs_min", -24.0)) + seg_offset

    while True:
        # 每功能段各有獨立 qc 額度（scope=segment_type），不再三段共用一份（G-01）。
        stoploss.tick(job.id, "qc", scope=segment_type)
        if not await stoploss.check(job.id, "qc", db, scope=segment_type):
            raise StoplossExceeded("qc")

        # 每輪重生換 seed：破 ComfyUI 快取（否則重生回同一檔），並記進 meta（H-2）。
        seed = _new_seed()
        overrides = _merge_overrides(
            copy.deepcopy(base_overrides),
            _seed_overrides(route["workflow_json"], seed),
        )
        path: Optional[str] = None
        try:
            paths = await comfy.submit_and_fetch(
                route["endpoint"], route["workflow_json"], overrides, output_dir
            )
            path = paths[0] if paths else None
        except Exception as e:
            logger.warning("S-016: %s segment gen failed: %s", segment_type, e)

        if path is None:
            continue  # 生成失敗 → 續生（受停損上限保護）

        qc_data = await run_audio_qc(path, anchor_bpm=anchor_bpm, thresholds=seg_thresholds)
        qc = QcResult(id=str(uuid.uuid4()), **qc_data)
        db.add(qc)
        await db.flush()

        dev = qc.deviation_from_anchor
        ok = bool(qc.passed) and (dev is None or dev <= dev_max)

        asset = Asset(
            id=str(uuid.uuid4()),
            job_id=job.id,
            type="music",
            variant_index=0,
            path=path,
            is_winner=False,
            is_rejected=not ok,
            qc_result_id=qc.id,
            status="candidate" if ok else "archived",
            meta={"role": segment_type, "seed": seed},
        )
        db.add(asset)
        await db.commit()

        if ok:
            logger.info("S-016: %s 功能段 QC 合格 job=%s", segment_type, job.id)
            return path
        logger.info("S-016: %s 功能段 QC 不合格 (passed=%s dev=%s) → 重生 job=%s",
                    segment_type, qc.passed, dev, job.id)


async def _gen_family_member(
    kind: str,
    music_dna: dict,
    parent_bpm: Optional[float],
    route: dict,
    comfy,
    output_dir: str,
) -> tuple[Optional[str], int]:
    """生成家族成員（variation / extension）；沿用錨點 bpm/keyscale。

    回 (path, seed)；失敗回 (None, seed)。每次亂數 seed 破快取並供 meta 重現（H-2）。
    """
    prefix = {
        "variation": "variation of the main theme, same key and tempo, ",
        "extension": "seamless continuation, same key and tempo, ",
    }.get(kind, "")
    variation = dict(music_dna)
    variation["mood"] = prefix + variation.get("mood", "")
    if parent_bpm:
        variation["tempo_bpm"] = parent_bpm     # 家族同速：override 用錨點 bpm
    prompt = _music_dna_to_prompt(variation)
    seed = _new_seed()
    overrides = _build_music_overrides(route["workflow_json"], prompt, variation)
    _merge_overrides(overrides, _seed_overrides(route["workflow_json"], seed))
    try:
        paths = await comfy.submit_and_fetch(
            route["endpoint"], route["workflow_json"], overrides, output_dir
        )
        return (paths[0] if paths else None), seed
    except Exception as e:
        logger.warning("S-021: %s 家族成員生成失敗: %s", kind, e)
        return None, seed


async def _select_anchor_by_nurture(
    cand_list: list,
    music_dna: dict,
    route: dict,
    comfy,
    output_dir: str,
    thresholds: dict,
    job: VideoJob,
    db: AsyncSession,
    stoploss,
):
    """育成測試選錨點（S-021 / FR-051 / D6）。

    入圍：`passed` 且 loop_score 由高到低取前 `nurture_candidates` 個。
    每入圍候選各生 1 變奏 + 1 延伸 → QC（帶錨點 bpm）→ 算 family_consistency。
    錨點＝一致性最高且 `loop_score ≥ loop_score_min` 者；全不達門檻 → 退而求其次用
    第一個 passed（記 warning + meta.anchor_fallback=True，非無限重生）。
    每育成一候選 tick("nurturing")，達上限 → StoplossExceeded("nurturing")。
    家族成員一律存 Asset（meta.role/parent），留給 P4 編排取用。
    回 (anchor_asset, anchor_qc) 或 (None, None)。
    """
    passed = [(a, q) for a, q in cand_list if q.passed and q.loop_score is not None]
    if not passed:
        return None, None
    passed.sort(key=lambda t: t[1].loop_score, reverse=True)

    n = int(thresholds.get("nurture_candidates", 2))
    loop_min = float(thresholds.get("loop_score_min", 0.70))
    shortlist = passed[:n]

    best = None            # (asset, qc)
    best_score = -1.0
    for asset, qc in shortlist:
        stoploss.tick(job.id, "nurturing", scope="nurture")
        if not await stoploss.check(job.id, "nurturing", db, scope="nurture"):
            raise StoplossExceeded("nurturing")

        members_qc = []
        for kind in ("variation", "extension"):
            path, seed = await _gen_family_member(kind, music_dna, qc.bpm, route, comfy, output_dir)
            if path is None:
                members_qc.append(None)
                continue
            mqc_data = await run_audio_qc(path, anchor_bpm=qc.bpm, thresholds=thresholds)
            mqc = QcResult(id=str(uuid.uuid4()), **mqc_data)
            db.add(mqc)
            await db.flush()
            db.add(Asset(
                id=str(uuid.uuid4()), job_id=job.id, type="music", variant_index=0,
                path=path, is_winner=False, qc_result_id=mqc.id, status="candidate",
                meta={"role": kind, "parent": asset.id, "seed": seed},
            ))
            members_qc.append(mqc)

        cons = family_consistency(qc, members_qc)
        logger.info("S-021: 候選 %s 家族一致性=%.3f loop=%.3f", asset.id, cons, qc.loop_score)
        if qc.loop_score >= loop_min and cons > best_score:
            best, best_score = (asset, qc), cons

    if best is not None:
        return best

    # 全不達 loop_score_min → 退而求其次（第一個 passed），記 warning
    fb_asset, fb_qc = passed[0]
    fb_asset.meta = {**(fb_asset.meta or {}), "anchor_fallback": True}
    logger.warning("S-021: job %s 無候選達 loop_score_min=%.2f → fallback 第一個 passed",
                   job.id, loop_min)
    return fb_asset, fb_qc


async def _collect_family(job: VideoJob, anchor_id: str, db: AsyncSession) -> dict:
    """從 DB 撈 P3 育成產出的家族成員（variation/extension），各取一段（優先屬本錨點）。

    回 {"variation": path?, "extension": path?}（缺者不含鍵）。
    """
    rows = (await db.execute(
        select(Asset).where(
            Asset.job_id == job.id, Asset.type == "music",
            Asset.is_rejected.is_(False),
        )
    )).scalars().all()
    out: dict = {}
    for role in ("variation", "extension"):
        # 優先屬本錨點的成員，其次任一同 role
        own = [a for a in rows if (a.meta or {}).get("role") == role
               and (a.meta or {}).get("parent") == anchor_id]
        any_role = [a for a in rows if (a.meta or {}).get("role") == role]
        pick = (own or any_role)
        if pick:
            out[role] = pick[0].path
    return out


async def _probe_duration(path: str, fallback: float = 60.0) -> float:
    """ffprobe 取時長（秒）；失敗回 fallback。"""
    try:
        _, stdout, _ = await run_ffprobe(
            "-v", "quiet", "-print_format", "json", "-show_format", path,
        )
        return float(json.loads(stdout)["format"]["duration"])
    except Exception:
        return fallback


async def _arrange_family(
    segment_paths: dict, target_secs: int, output_path: str,
) -> bool:
    """完整素材家族編排（S-023）：plan_arrangement 排序 → 段落級響度 → 硬切 concat → 整段響度。

    - 段落間硬切（D-011），無淡化。
    - 段落級 loudnorm 拉齊音量避免硬切落差；整段雙趟 loudnorm 到 I=-14（FR-055）。
    - > 2 小時：plan_two_pieces 拆兩首（同素材、段序不同），首尾相接。
    main 不存在則回退舊 _arrange_music（僅 intro/main/outro）。
    """
    if "main" not in segment_paths:
        return False

    durs = {role: await _probe_duration(p) for role, p in segment_paths.items()}
    if target_secs > 3600:
        pieces = plan_two_pieces(target_secs, durs)
        sequence = [s for piece in pieces for s in piece]
    else:
        sequence = plan_arrangement(target_secs, durs)

    if not sequence:
        # 保底：家族不全時退回舊編排（intro/main/outro）
        return await _arrange_music(
            anchor_path=segment_paths["main"],
            intro_path=segment_paths.get("intro"),
            outro_path=segment_paths.get("outro"),
            target_secs=target_secs,
            output_path=output_path,
        )

    with tempfile.TemporaryDirectory(prefix="bgmf_arr_") as tmp:
        # 段落級響度（每個 unique role 標準化一次）
        norm: dict = {}
        for role, p in segment_paths.items():
            npath = os.path.join(tmp, f"{role}.wav")
            norm[role] = npath if await _normalize_segment(p, npath) else p

        # 依序列硬切 concat
        concat_list = os.path.join(tmp, "arr_concat.txt")
        with open(concat_list, "w") as f:
            for role in sequence:
                p = norm.get(role)
                if p and os.path.exists(p):
                    f.write(f"file '{p}'\n")

        raw_concat = os.path.join(tmp, "arr_raw.wav")
        rc, err = await run_ffmpeg(
            "-f", "concat", "-safe", "0", "-i", concat_list,
            "-t", str(target_secs), "-c:a", "pcm_s16le", "-ar", "44100",
            raw_concat,
        )
        if rc != 0:
            logger.error("S-023 arrange: concat 失敗: %s", err)
            return False

        # 整段雙趟 loudnorm → 輸出
        return await _normalize_master(raw_concat, output_path)


def _plan_main_repeats(
    target_secs: float,
    anchor_dur: float,
    intro_dur: float = 0.0,
    outro_dur: float = 0.0,
) -> int:
    """主段（錨點）要重複幾次才補滿 target（扣掉 intro/outro）。"""
    main_needed = max(0.0, target_secs - intro_dur - outro_dur)
    return math.ceil(main_needed / max(anchor_dur, 1.0))


async def _arrange_music(
    anchor_path: str,
    intro_path: Optional[str],
    outro_path: Optional[str],
    target_secs: int,
    output_path: str,
) -> bool:
    """
    ffmpeg concat 排列音樂段落到 target_secs。
    段落間直切（D-011），不做淡化。
    主段（anchor）重用補滿；功能段（intro/outro）各一次。
    """
    with tempfile.TemporaryDirectory(prefix="bgmf_music_") as tmp:
        # 取 anchor 時長
        rc, stdout, _ = await run_ffprobe(
            "-v", "quiet", "-print_format", "json", "-show_format", anchor_path,
        )
        try:
            anchor_dur = float(json.loads(stdout)["format"]["duration"])
        except Exception:
            anchor_dur = 60.0  # fallback

        intro_dur = 0.0
        outro_dur = 0.0
        if intro_path:
            _, s2, _ = await run_ffprobe(
                "-v", "quiet", "-print_format", "json", "-show_format", intro_path,
            )
            try:
                intro_dur = float(json.loads(s2)["format"]["duration"])
            except Exception:
                intro_dur = 0.0

        if outro_path:
            _, s3, _ = await run_ffprobe(
                "-v", "quiet", "-print_format", "json", "-show_format", outro_path,
            )
            try:
                outro_dur = float(json.loads(s3)["format"]["duration"])
            except Exception:
                outro_dur = 0.0

        # 計算主段需要多少次
        main_repeats = _plan_main_repeats(target_secs, anchor_dur, intro_dur, outro_dur)

        # 建 concat list
        concat_list = os.path.join(tmp, "music_concat.txt")
        with open(concat_list, "w") as f:
            if intro_path and os.path.exists(intro_path):
                f.write(f"file '{intro_path}'\n")
            for _ in range(main_repeats):
                f.write(f"file '{anchor_path}'\n")
            if outro_path and os.path.exists(outro_path):
                f.write(f"file '{outro_path}'\n")

        raw_concat = os.path.join(tmp, "music_raw.wav")
        rc, err = await run_ffmpeg(
            "-f", "concat", "-safe", "0", "-i", concat_list,
            "-t", str(target_secs),
            "-c", "copy",
            raw_concat,
        )
        if rc != 0:
            # 若 copy 失敗（不同格式），re-encode
            rc, err = await run_ffmpeg(
                "-f", "concat", "-safe", "0", "-i", concat_list,
                "-t", str(target_secs),
                "-c:a", "pcm_s16le", "-ar", "44100",
                raw_concat,
            )
            if rc != 0:
                logger.error("S-016 arrange: concat failed: %s", err)
                return False

        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        rc, err = await run_ffmpeg(
            "-i", raw_concat,
            "-c:a", "aac", "-b:a", "192k",
            output_path,
        )
        if rc != 0:
            logger.error("S-016 arrange: aac encode failed: %s", err)
            return False

    return True


# 響度標準化（FR-055）：段落級單趟避免硬切處音量落差；整段雙趟（量測→帶 measured_*）到 I=-14。
_LOUDNORM_TARGET = "I=-14:TP=-1.5:LRA=11"


def _parse_loudnorm_json(stderr: str) -> Optional[dict]:
    """從 ffmpeg loudnorm print_format=json 的 stderr 尾端擷取量測 JSON。失敗回 None。"""
    if not stderr:
        return None
    start = stderr.rfind("{")
    end = stderr.rfind("}")
    if start == -1 or end == -1 or end < start:
        return None
    try:
        data = json.loads(stderr[start:end + 1])
        if "input_i" in data:
            return data
    except Exception:
        return None
    return None


async def _normalize_segment(in_path: str, out_path: str) -> bool:
    """段落級 loudnorm（單趟）：concat 前每段拉齊，避免硬切處音量落差。"""
    rc, err = await run_ffmpeg(
        "-i", in_path, "-af", f"loudnorm={_LOUDNORM_TARGET}",
        "-c:a", "pcm_s16le", "-ar", "44100", out_path,
    )
    if rc != 0:
        logger.warning("loudnorm 段落級失敗 (%s): %s", in_path, err)
    return rc == 0


async def _normalize_master(in_path: str, out_path: str) -> bool:
    """整段 loudnorm（雙趟）：第一趟量測 → 第二趟帶 measured_* 線性正規化到 I=-14（YouTube 標準）。"""
    # pass 1：量測
    _, err = await run_ffmpeg(
        "-i", in_path, "-af", f"loudnorm={_LOUDNORM_TARGET}:print_format=json",
        "-f", "null", "-",
    )
    measured = _parse_loudnorm_json(err)
    af = f"loudnorm={_LOUDNORM_TARGET}"
    if measured:
        af += (
            f":measured_I={measured['input_i']}"
            f":measured_TP={measured['input_tp']}"
            f":measured_LRA={measured['input_lra']}"
            f":measured_thresh={measured['input_thresh']}"
            ":linear=true"
        )
    # pass 2：套用
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    rc, err2 = await run_ffmpeg(
        "-i", in_path, "-af", af, "-c:a", "aac", "-b:a", "192k", out_path,
    )
    if rc != 0:
        logger.error("loudnorm 整段失敗 (%s): %s", in_path, err2)
    return rc == 0


async def _mix_audio_video(
    video_path: str,
    audio_path: str,
    output_path: str,
) -> bool:
    """ffmpeg 音影合成：video + audio → output（音訊頭尾淡入淡出）。"""
    # 取影片時長做 afade
    rc, stdout, _ = await run_ffprobe(
        "-v", "quiet", "-print_format", "json", "-show_format", video_path,
    )
    try:
        vid_dur = float(json.loads(stdout)["format"]["duration"])
    except Exception:
        vid_dur = None

    fade_filter = "aformat=sample_fmts=fltp:channel_layouts=stereo"
    if vid_dur:
        fade_out = max(0.0, vid_dur - 2.0)
        fade_filter = (
            f"afade=t=in:st=0:d=2,afade=t=out:st={fade_out:.2f}:d=2,"
            "aformat=sample_fmts=fltp:channel_layouts=stereo"
        )

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    rc, err = await run_ffmpeg(
        "-i", video_path,
        "-i", audio_path,
        "-map", "0:v:0",
        "-map", "1:a:0",
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", "192k",
        "-af", fade_filter,
        "-shortest",
        output_path,
        timeout=14400.0,
    )
    if rc != 0:
        logger.error("S-016 mix: ffmpeg failed: %s", err)
        return False
    return True
