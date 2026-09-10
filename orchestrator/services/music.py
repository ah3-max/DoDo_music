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
import json
import logging
import math
import os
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
from orchestrator.stoploss import StoplossExceeded, get_stoploss_manager
from orchestrator.system_kv import get_qc_thresholds
from orchestrator.utils import parse_llm_json, run_ffmpeg, run_ffprobe

logger = logging.getLogger(__name__)

MUSIC_CANDIDATES = 3
MAX_FUNC_SEGMENT_REPEATS = 4   # D-024：功能段重用上限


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

    # ── 4. 生候選 + QC + 選錨點 ────────────────────────────────
    anchor_path: Optional[str] = None
    anchor_bpm: Optional[float] = None
    anchor_asset: Optional[Asset] = None
    anchor_qc: Optional[QcResult] = None

    for i in range(MUSIC_CANDIDATES):
        overrides = _build_music_overrides(route["workflow_json"], music_prompt, music_dna)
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
                meta={"role": "candidate", "round": i},
            )
            db.add(asset)
            await db.flush()

            # P1：錨點先維持「第一個 passed」（P3 換家族一致性）
            if qc.passed and anchor_path is None:
                anchor_path = path
                anchor_bpm = qc.bpm
                anchor_asset = asset
                anchor_qc = qc

    if not anchor_path:
        await db.commit()
        logger.error("S-015: no QC-passing candidate for job %s", job.id)
        return False

    anchor_asset.is_winner = True
    anchor_asset.status = "selected"
    # 錨點自身對「自己」偏離 0：補寫讓 music auto gate 讀到完整指標（否則 deviation=None → fail-closed）
    anchor_qc.deviation_from_anchor = 0.0
    await db.commit()
    logger.info("S-015 done: job=%s anchor=%s bpm=%.1f", job.id, anchor_path, anchor_bpm or 0)

    # ── 5. 功能段：進場 + 收尾（跑 QC，不合格則重生，受 qc 停損）───────────────
    stoploss = get_stoploss_manager()
    intro_path = await _gen_functional_segment_qc(
        "intro", music_dna, route, comfy, candidates_dir,
        anchor_bpm, thresholds, job, db, stoploss,
    )
    outro_path = await _gen_functional_segment_qc(
        "outro", music_dna, route, comfy, candidates_dir,
        anchor_bpm, thresholds, job, db, stoploss,
    )

    # ── 6. 音樂編排：拼接到 target 長度 ────────────────────────
    target_secs = job.length_target_min * 60
    music_dir = os.path.join(job.project_dir, "selected")
    os.makedirs(music_dir, exist_ok=True)
    full_music_path = os.path.join(music_dir, "music_full.aac")

    ok = await _arrange_music(
        anchor_path=anchor_path,
        intro_path=intro_path,
        outro_path=outro_path,
        target_secs=target_secs,
        output_path=full_music_path,
    )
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


def _music_dna_to_prompt(music_dna: dict) -> str:
    parts = []
    if m := music_dna.get("mood"):
        parts.append(m)
    if i := music_dna.get("instrumentation"):
        parts.append(", ".join(i) if isinstance(i, list) else str(i))
    if k := music_dna.get("key"):
        parts.append(f"{k} key")
    if b := music_dna.get("tempo_bpm"):
        parts.append(f"{b} BPM")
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
    overrides = _build_music_overrides(route["workflow_json"], prompt, variation)
    dev_max = float(thresholds.get("deviation_max", 0.10))

    while True:
        stoploss.tick(job.id, "qc")
        if not await stoploss.check(job.id, "qc", db):
            raise StoplossExceeded("qc")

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

        qc_data = await run_audio_qc(path, anchor_bpm=anchor_bpm, thresholds=thresholds)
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
            meta={"role": segment_type},
        )
        db.add(asset)
        await db.commit()

        if ok:
            logger.info("S-016: %s 功能段 QC 合格 job=%s", segment_type, job.id)
            return path
        logger.info("S-016: %s 功能段 QC 不合格 (passed=%s dev=%s) → 重生 job=%s",
                    segment_type, qc.passed, dev, job.id)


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
