"""
S-013：run_image_stage — 圖片生成 + 基本選圖
S-014：run_video_stage — 圖生影片 + 循環組裝 + 字卡

依 DNA.visual_style 組 prompt → ComfyUI 生圖 → 評審 LLM 選冠軍 → 儲存 Asset。
冠軍圖 → image-to-video workflow → 首尾幀相似度檢查 → ffmpeg 循環補長 + 頭尾淡入淡出 + Pillow 字卡。

注意事項：
  - 片段間硬切（NG-009）；只有整片頭尾淡入淡出（D-010/D-011）。
  - ffmpeg 與 ComfyUI 在 Docker 環境執行，本機開發環境不一定有 ffmpeg。
  - 路由表查無 workflow 時回 False（讓狀態機標 error，不讓系統卡死）。
"""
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
from orchestrator.models.db import Asset, DnaScript, VideoJob
from orchestrator.routing import RoutingError, resolve_route
from orchestrator.utils import parse_llm_json, run_ffmpeg, run_ffprobe

logger = logging.getLogger(__name__)

SIMILARITY_THRESHOLD = 0.80   # 首尾幀相似度門檻（低於此值不可用）
FADE_SECS = 2.0                # 整片頭尾淡入淡出秒數
CAPTION_SECS = 5.0             # 字卡顯示秒數
IMAGE_CANDIDATES = 5           # 生圖數量（S-013）

# 預設負向提示詞（P2；日後由 B 軌風格預設覆蓋，接手說明 §7.1）。
DEFAULT_NEGATIVE = "blurry, low quality, distorted, text, watermark, deformed, extra limbs"

# 字型搜尋順序（容忍找不到，會 fallback 到無字型的灰塊）
_FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
]


# ─────────────────────────────────────────────────
# S-013 ── 圖片生成 + 基本選圖
# ─────────────────────────────────────────────────

async def run_image_stage(job: VideoJob, db: AsyncSession) -> bool:
    """Stage 2：依 DNA.visual_style 生 5 張圖，評審選冠軍，寫 Asset。"""
    dna = await _get_dna(job, db)
    if not dna or not dna.visual_style:
        logger.error("S-013: no visual_style in DNA for job %s", job.id)
        return False

    try:
        route = await resolve_route("image", db)
    except RoutingError as e:
        logger.error("S-013: routing error for job %s: %s", job.id, e)
        return False

    prompt = _build_image_prompt(dna.visual_style)
    candidates_dir = os.path.join(job.project_dir, "candidates")
    comfy = get_comfy_client()
    all_paths: list[str] = []

    for i in range(IMAGE_CANDIDATES):
        seed = random.randint(0, 2**31 - 1)
        overrides = _build_prompt_overrides(route["workflow_json"], prompt, seed)
        try:
            paths = await comfy.submit_and_fetch(
                route["endpoint"], route["workflow_json"], overrides, candidates_dir
            )
            all_paths.extend(paths)
        except Exception as e:
            logger.warning("S-013: image %d generation failed for job %s: %s", i, job.id, e)

    if not all_paths:
        logger.error("S-013: all image generations failed for job %s", job.id)
        return False

    valid_paths = [p for p in all_paths if _basic_image_filter(p)] or all_paths
    winner_idx = await _llm_select_winner(dna, valid_paths, db)

    for i, path in enumerate(valid_paths):
        is_winner = i == winner_idx
        db.add(Asset(
            id=str(uuid.uuid4()),
            job_id=job.id,
            type="image",
            variant_index=i,
            path=path,
            is_winner=is_winner,
            status="selected" if is_winner else "candidate",
        ))
    await db.commit()
    logger.info("S-013 done: job=%s candidates=%d winner=%d", job.id, len(valid_paths), winner_idx)
    return True


# ─────────────────────────────────────────────────
# S-014 ── 圖生影片 + 循環組裝
# ─────────────────────────────────────────────────

async def run_video_stage(job: VideoJob, db: AsyncSession) -> bool:
    """Stage 3：冠軍圖 → image-to-video → 首尾幀檢查 → ffmpeg 循環+淡化+字卡 → Asset。"""
    # 取冠軍圖
    winner_img = (await db.execute(
        select(Asset).where(
            Asset.job_id == job.id,
            Asset.type == "image",
            Asset.is_winner.is_(True),
        )
    )).scalar_one_or_none()

    if not winner_img:
        logger.error("S-014: no winner image for job %s", job.id)
        return False

    try:
        route = await resolve_route("video", db)
    except RoutingError as e:
        logger.error("S-014: routing error for job %s: %s", job.id, e)
        return False

    # 上傳冠軍圖到 ComfyUI
    comfy = get_comfy_client()
    selected_dir = os.path.join(job.project_dir, "selected")
    os.makedirs(selected_dir, exist_ok=True)

    try:
        uploaded_name = await comfy.upload_image(route["endpoint"], winner_img.path)
    except Exception as e:
        logger.error("S-014: upload image failed for job %s: %s", job.id, e)
        return False

    overrides = _build_img2video_overrides(route["workflow_json"], uploaded_name)

    try:
        clip_paths = await comfy.submit_and_fetch(
            route["endpoint"], route["workflow_json"], overrides, selected_dir
        )
    except Exception as e:
        logger.error("S-014: img2video generation failed for job %s: %s", job.id, e)
        return False

    if not clip_paths:
        logger.error("S-014: no video output for job %s", job.id)
        return False

    clip_path = clip_paths[0]

    # 首尾幀相似度檢查
    similarity = await _check_frame_similarity(clip_path)
    if similarity < SIMILARITY_THRESHOLD:
        logger.error(
            "S-014: frame similarity %.3f < %.3f for job %s — clip not usable",
            similarity, SIMILARITY_THRESHOLD, job.id,
        )
        return False

    # 取 DNA captions
    dna = await _get_dna(job, db)
    captions = dna.captions if dna else {}
    intro_text = (captions or {}).get("intro", "")
    outro_text = (captions or {}).get("outro", "")

    # 組裝：字卡 + 循環底片 + 淡入淡出
    target_secs = job.length_target_min * 60
    output_path = os.path.join(selected_dir, "base_video.mp4")

    success = await _assemble_video(
        clip_path, target_secs, output_path,
        intro_text=intro_text, outro_text=outro_text,
    )
    if not success:
        return False

    db.add(Asset(
        id=str(uuid.uuid4()),
        job_id=job.id,
        type="video",
        variant_index=0,
        path=output_path,
        is_winner=True,
        status="selected",
    ))
    await db.commit()
    logger.info("S-014 done: job=%s video=%s", job.id, output_path)
    return True


# ─────────────────────────────────────────────────
# 共用 helpers
# ─────────────────────────────────────────────────

async def _get_dna(job: VideoJob, db: AsyncSession) -> Optional[DnaScript]:
    return (await db.execute(
        select(DnaScript).where(DnaScript.job_id == job.id)
    )).scalar_one_or_none()


def _build_image_prompt(visual_style: dict) -> str:
    parts = []
    if s := visual_style.get("setting"):
        parts.append(s)
    if p := visual_style.get("palette"):
        parts.append(", ".join(p) + " color palette")
    if m := visual_style.get("motion_elements"):
        parts.append(", ".join(m))
    parts += ["high quality", "cinematic", "atmospheric", "detailed"]
    return ", ".join(parts)


def _find_nodes_by_type(workflow: dict, class_type: str) -> list[str]:
    return [nid for nid, n in workflow.items() if n.get("class_type") == class_type]


def _locate_prompt_nodes(workflow: dict) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """沿 KSampler 的 positive/negative 連線定位正向/負向文字節點與 sampler 節點。

    回 (positive_nid, negative_nid, sampler_nid)。這是兼容任何匯出 workflow 的關鍵：
    不靠「第一/第二個 CLIPTextEncode」的順序假設，而是跟著 sampler 的實際接線走
    （P2；video 與 bench 共用此定位，B 軌影片 workflow 也復用，接手說明 §4.4）。
    找不到 sampler → fallback 用 CLIPTextEncode 的出現順序（第一=正向、第二=負向）。
    """
    samplers = (
        _find_nodes_by_type(workflow, "KSampler")
        + _find_nodes_by_type(workflow, "KSamplerAdvanced")
    )
    if samplers:
        snid = samplers[0]
        sinputs = workflow[snid].get("inputs", {})

        def _linked(field: str) -> Optional[str]:
            link = sinputs.get(field)
            # ComfyUI 連線格式：[node_id, output_index]
            if isinstance(link, (list, tuple)) and link and str(link[0]) in workflow:
                return str(link[0])
            return None

        pos = _linked("positive")
        neg = _linked("negative")
        if pos or neg:
            return pos, neg, snid

    # fallback：無 sampler 或連線讀不到 → 靠 CLIPTextEncode 順序
    clips = _find_nodes_by_type(workflow, "CLIPTextEncode")
    pos = clips[0] if len(clips) >= 1 else None
    neg = clips[1] if len(clips) >= 2 else None
    snid = samplers[0] if samplers else None
    return pos, neg, snid


def _build_prompt_overrides(
    workflow: dict, positive: str, seed: int, negative: Optional[str] = None,
) -> dict:
    """組 image workflow 覆寫：正向文字（必）、負向文字（可選）、sampler seed。

    節點定位走 `_locate_prompt_nodes`（跟著 sampler 接線，不靠 CLIPTextEncode 順序）。
    """
    overrides: dict = {}
    pos_nid, neg_nid, snid = _locate_prompt_nodes(workflow)
    if pos_nid:
        overrides[pos_nid] = {"inputs": {"text": positive}}
    if negative is not None and neg_nid and neg_nid != pos_nid:
        overrides[neg_nid] = {"inputs": {"text": negative}}
    if snid:
        overrides.setdefault(snid, {"inputs": {}})
        overrides[snid]["inputs"]["seed"] = seed
    return overrides


def _build_img2video_overrides(workflow: dict, uploaded_filename: str) -> dict:
    overrides: dict = {}
    load_nodes = _find_nodes_by_type(workflow, "LoadImage")
    if load_nodes:
        overrides[load_nodes[0]] = {"inputs": {"image": uploaded_filename}}
    return overrides


def _basic_image_filter(path: str) -> bool:
    if not os.path.exists(path) or os.path.getsize(path) < 10_240:
        return False
    try:
        from PIL import Image
        with Image.open(path) as img:
            return img.width >= 256 and img.height >= 256
    except Exception:
        return False


async def _llm_select_winner(dna: DnaScript, paths: list[str], db: AsyncSession) -> int:
    if len(paths) == 1:
        return 0
    llm = get_llm_client()
    vs = json.dumps(dna.visual_style or {}, ensure_ascii=False)
    messages = [{
        "role": "user",
        "content": (
            f"以下是依 DNA 視覺風格生成的 {len(paths)} 張候選圖片（編號 0 到 {len(paths)-1}）。\n"
            f"DNA 視覺風格：{vs}\n"
            "請依 DNA 評分並選出最符合的冠軍。\n"
            f"只輸出 JSON：{{\"winner_index\": 0~{len(paths)-1}, \"reason\": \"...\"}}"
        ),
    }]
    try:
        raw = await llm.chat("評審", messages, db=db, images=paths)
        result = parse_llm_json(raw, fallback=None)
        if result and 0 <= result.get("winner_index", -1) < len(paths):
            return int(result["winner_index"])
    except Exception as e:
        logger.warning("S-013: LLM reviewer failed: %s", e)
    return 0


def _similarity_fallback(reason: str) -> float:
    """
    抽幀/PIL 取不到首尾幀時的相似度回退值（S-024 G3 / 收尾回填 D2 fail-closed）。

    - production：回 0.0（低於 SIMILARITY_THRESHOLD，不放行 → 不讓 auto 判定關誤放可見接縫）。
    - dev：回 1.0（graceful，不擋本機無 ffmpeg/PIL 的開發環境）。
    兩者皆記 warning（D2 驗收：抽幀失敗一定有 warning log）。
    """
    from orchestrator.config import settings
    if settings.is_production:
        logger.warning("S-014: 首尾幀相似度依據缺失（%s）— production fail-closed → 回 0.0", reason)
        return 0.0
    logger.warning("S-014: 首尾幀相似度依據缺失（%s）— dev graceful → 回 1.0", reason)
    return 1.0


async def _check_frame_similarity(video_path: str) -> float:
    """擷取首尾幀，回傳 PIL 灰階相似度 0~1（越高越相似）。

    取不到依據（無 PIL / 抽幀失敗 / 解析例外）一律走 _similarity_fallback：
    production fail-closed、dev graceful（G3 / D2）。
    """
    try:
        import numpy as np
        from PIL import Image
    except ImportError:
        return _similarity_fallback("PIL/numpy 未安裝")

    with tempfile.TemporaryDirectory() as tmp:
        first = os.path.join(tmp, "first.png")
        last = os.path.join(tmp, "last.png")

        rc1, e1 = await run_ffmpeg("-i", video_path, "-frames:v", "1", first)
        rc2, e2 = await run_ffmpeg("-sseof", "-0.5", "-i", video_path,
                                    "-frames:v", "1", last)

        if rc1 != 0 or not os.path.exists(first):
            return _similarity_fallback(f"無法抽首幀: {e1}")

        if rc2 != 0 or not os.path.exists(last):
            return _similarity_fallback(f"無法抽尾幀: {e2}")

        try:
            with Image.open(first) as i1, Image.open(last) as i2:
                a1 = np.array(i1.convert("L").resize((64, 64)), dtype=float)
                a2 = np.array(i2.convert("L").resize((64, 64)), dtype=float)
            diff = np.abs(a1 - a2).mean() / 255.0
            return 1.0 - diff
        except Exception as e:
            return _similarity_fallback(f"相似度計算例外: {e}")


def _find_font() -> Optional[str]:
    for p in _FONT_CANDIDATES:
        if os.path.exists(p):
            return p
    return None


def _make_caption_png(text: str, width: int, height: int) -> Optional[bytes]:
    """用 Pillow 產生底部字幕條 PNG（RGBA），找不到字型時回 None。"""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return None

    if not text:
        return None

    bar_h = max(60, height // 10)
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, height - bar_h, width, height], fill=(0, 0, 0, 180))

    font_path = _find_font()
    font_size = bar_h - 20
    try:
        font = ImageFont.truetype(font_path, font_size) if font_path else ImageFont.load_default()
    except Exception:
        font = ImageFont.load_default()

    try:
        bbox = draw.textbbox((0, 0), text, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    except AttributeError:
        tw, th = font.getsize(text)

    x = max(0, (width - tw) // 2)
    y = height - bar_h + (bar_h - th) // 2
    draw.text((x, y), text, font=font, fill=(255, 255, 255, 255))

    import io
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


async def _assemble_video(
    clip_path: str,
    target_secs: int,
    output_path: str,
    intro_text: str = "",
    outro_text: str = "",
) -> bool:
    """
    組裝完整影片：
      1. 取得 clip 時長與解析度
      2. 用 concat demuxer 循環補滿 target_secs（片段間硬切）
      3. 用 Pillow 建字幕 PNG → ffmpeg 製作 5 秒字卡 clip
      4. 最終 concat：intro_card + looped_main + outro_card
      5. 整片頭尾加淡入淡出（re-encode）

    所有 ffmpeg 步驟都在系統 tmp 目錄中進行。
    """
    with tempfile.TemporaryDirectory(prefix="bgmf_video_") as tmp:
        # ── 1. 取 clip 時長 & 解析度 ──────────────────────────────
        rc, stdout, _ = await run_ffprobe(
            "-v", "quiet", "-print_format", "json",
            "-show_format", "-show_streams", clip_path,
        )
        if rc != 0:
            logger.error("S-014 assemble: ffprobe failed on %s", clip_path)
            return False

        try:
            info = json.loads(stdout)
            clip_dur = float(info["format"]["duration"])
            vid_streams = [s for s in info.get("streams", []) if s["codec_type"] == "video"]
            w = int(vid_streams[0]["width"]) if vid_streams else 1024
            h = int(vid_streams[0]["height"]) if vid_streams else 576
        except (KeyError, ValueError, IndexError) as e:
            logger.error("S-014 assemble: parse probe failed: %s", e)
            return False

        # ── 2. 循環底片 ──────────────────────────────────────────
        loop_count = math.ceil(target_secs / max(clip_dur, 1.0))
        concat_list = os.path.join(tmp, "loop.txt")
        with open(concat_list, "w") as f:
            for _ in range(loop_count):
                f.write(f"file '{clip_path}'\n")

        looped_path = os.path.join(tmp, "looped.mp4")
        rc, err = await run_ffmpeg(
            "-f", "concat", "-safe", "0", "-i", concat_list,
            "-t", str(target_secs), "-c", "copy", "-an", looped_path,
        )
        if rc != 0:
            logger.error("S-014 assemble: loop concat failed: %s", err)
            return False

        # ── 3. 字卡 clips ────────────────────────────────────────
        parts = []

        for label, text in [("intro", intro_text), ("outro", outro_text)]:
            card_path = os.path.join(tmp, f"{label}_card.mp4")
            png_data = _make_caption_png(text, w, h)

            if png_data:
                png_path = os.path.join(tmp, f"{label}.png")
                with open(png_path, "wb") as f:
                    f.write(png_data)
                rc, err = await run_ffmpeg(
                    "-loop", "1", "-i", png_path,
                    "-t", str(int(CAPTION_SECS)),
                    "-c:v", "libx264", "-preset", "fast", "-crf", "23",
                    "-pix_fmt", "yuv420p",
                    "-vf", f"scale={w}:{h}",
                    card_path,
                )
                if rc == 0:
                    parts.append((label, card_path))
                else:
                    logger.warning("S-014: %s card encode failed: %s", label, err)
            # 若無文字或失敗，直接跳過字卡（不是硬性需求）

        # ── 4. 最終 concat ───────────────────────────────────────
        concat2 = os.path.join(tmp, "final_concat.txt")
        with open(concat2, "w") as f:
            intro_part = next((p for l, p in parts if l == "intro"), None)
            if intro_part:
                f.write(f"file '{intro_part}'\n")
            f.write(f"file '{looped_path}'\n")
            outro_part = next((p for l, p in parts if l == "outro"), None)
            if outro_part:
                f.write(f"file '{outro_part}'\n")

        pre_fade = os.path.join(tmp, "pre_fade.mp4")
        rc, err = await run_ffmpeg(
            "-f", "concat", "-safe", "0", "-i", concat2,
            "-c", "copy", pre_fade,
        )
        if rc != 0:
            # 如果 concat 因 codec 不相容失敗，改用 re-encode
            rc, err = await run_ffmpeg(
                "-f", "concat", "-safe", "0", "-i", concat2,
                "-c:v", "libx264", "-preset", "fast", "-crf", "23",
                "-pix_fmt", "yuv420p", pre_fade,
            )
            if rc != 0:
                logger.error("S-014 assemble: final concat failed: %s", err)
                return False

        # ── 5. 整片頭尾淡入淡出（re-encode）────────────────────
        # 取總時長
        rc2, stdout2, _ = await run_ffprobe(
            "-v", "quiet", "-print_format", "json", "-show_format", pre_fade,
        )
        if rc2 != 0:
            logger.error("S-014 assemble: ffprobe on pre_fade failed")
            return False

        total_dur = float(json.loads(stdout2)["format"]["duration"])
        fade_out_start = max(0.0, total_dur - FADE_SECS)

        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        rc, err = await run_ffmpeg(
            "-i", pre_fade,
            "-vf", (
                f"fade=t=in:st=0:d={FADE_SECS},"
                f"fade=t=out:st={fade_out_start:.2f}:d={FADE_SECS}"
            ),
            "-c:v", "libx264", "-preset", "fast", "-crf", "23",
            "-pix_fmt", "yuv420p", "-an",
            output_path,
            timeout=14400.0,
        )
        if rc != 0:
            logger.error("S-014 assemble: fade encode failed: %s", err)
            return False

    return True
