"""
S-017：上傳打包

Stage 5 — run_copy_stage:
    「文案」LLM → 標題 / 內文 / 標籤 JSON → 寫入 project_dir/ready/ 各 .txt

Stage 6 — run_package_stage:
    Pillow：取冠軍圖疊字卡文字 → cover/cover.jpg
    把成片 + 封面 + 文案一起整進 ready/
    job.status 不在此改（由狀態機推進到 stage > 6 後自動標 ready）

備注：
  - 封面圖永久保留（D-034），不列入媒體清理。
  - n8n / Telegram 通知（選填）在此觸發。
"""
import json
import logging
import os
import shutil
import uuid
from typing import Optional

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.clients.llm import get_llm_client
from orchestrator.config import settings
from orchestrator.models.db import Asset, DnaScript, VideoJob
from orchestrator.utils import parse_llm_json

logger = logging.getLogger(__name__)

_FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


# ─────────────────────────────────────────────────
# Stage 5：文案產生
# ─────────────────────────────────────────────────

async def run_copy_stage(job: VideoJob, db: AsyncSession) -> bool:
    """Stage 5：文案 LLM → title / body / tags → 存 .txt 到 ready/。"""
    dna = (await db.execute(
        select(DnaScript).where(DnaScript.job_id == job.id)
    )).scalar_one_or_none()
    if not dna:
        logger.error("S-017 copy: no DNA for job %s", job.id)
        return False

    framework = dna.copy_framework or "標題強調時段+情境，內文說氛圍，標籤覆蓋曲風+情緒"
    mood = dna.mood or "relaxing"
    refs = ", ".join(dna.references or [])
    duration_hint = f"{job.length_target_min} 分鐘"

    messages = [{
        "role": "user",
        "content": (
            f"影片資訊：\n"
            f"  時長：{duration_hint}\n"
            f"  氛圍/情緒：{mood}\n"
            f"  參考曲風：{refs}\n"
            f"  文案架構：{framework}\n\n"
            "請產出適合 YouTube 的文案，只輸出 JSON：\n"
            '{"title":"...","body":"...","tags":["...",...], "hashtags":["#...",...] }'
        ),
    }]

    llm = get_llm_client()
    try:
        raw = await llm.chat("文案", messages, db=db)
    except Exception as e:
        logger.error("S-017 copy: LLM failed for job %s: %s", job.id, e)
        return False

    copy_data = parse_llm_json(raw, fallback=None)
    if not copy_data:
        logger.error("S-017 copy: JSON parse failed for job %s, raw=%r", job.id, raw[:300])
        return False

    ready_dir = os.path.join(job.project_dir, "ready")
    os.makedirs(ready_dir, exist_ok=True)

    for key, filename in [("title", "title.txt"), ("body", "body.txt")]:
        val = copy_data.get(key, "")
        with open(os.path.join(ready_dir, filename), "w", encoding="utf-8") as f:
            f.write(val)

    tags = copy_data.get("tags", [])
    hashtags = copy_data.get("hashtags", [])
    with open(os.path.join(ready_dir, "tags.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(tags + hashtags))

    # 儲存完整文案 JSON 供日後查閱
    with open(os.path.join(ready_dir, "copy.json"), "w", encoding="utf-8") as f:
        json.dump(copy_data, f, ensure_ascii=False, indent=2)

    # 寫入 copy Asset 記錄
    db.add(Asset(
        id=str(uuid.uuid4()),
        job_id=job.id,
        type="copy",
        variant_index=0,
        path=os.path.join(ready_dir, "copy.json"),
        is_winner=True,
        status="selected",
    ))
    await db.commit()
    logger.info("S-017 copy done: job=%s title=%r", job.id, copy_data.get("title", "")[:40])
    return True


# ─────────────────────────────────────────────────
# Stage 6：打包
# ─────────────────────────────────────────────────

async def run_package_stage(job: VideoJob, db: AsyncSession) -> bool:
    """Stage 6：生封面 + 整進 ready/ + 發通知。"""
    # 取冠軍圖
    winner_img = (await db.execute(
        select(Asset).where(
            Asset.job_id == job.id,
            Asset.type == "image",
            Asset.is_winner.is_(True),
        )
    )).scalar_one_or_none()

    # 取成片
    final_video = (await db.execute(
        select(Asset).where(
            Asset.job_id == job.id,
            Asset.type == "video",
            Asset.is_winner.is_(True),
        )
    )).scalar_one_or_none()

    ready_dir = os.path.join(job.project_dir, "ready")
    cover_dir = os.path.join(job.project_dir, "cover")
    os.makedirs(ready_dir, exist_ok=True)
    os.makedirs(cover_dir, exist_ok=True)

    # 封面圖
    cover_path = os.path.join(cover_dir, "cover.jpg")
    dna = (await db.execute(
        select(DnaScript).where(DnaScript.job_id == job.id)
    )).scalar_one_or_none()

    # 讀文案標題（如果已寫）
    title_txt = os.path.join(ready_dir, "title.txt")
    overlay_text = job.title
    if os.path.exists(title_txt):
        with open(title_txt, encoding="utf-8") as f:
            overlay_text = f.read().strip()[:80]

    # 生封面
    if winner_img and os.path.exists(winner_img.path):
        _make_cover(winner_img.path, cover_path, overlay_text, dna)
    else:
        _make_cover_blank(cover_path, overlay_text)

    # 成片複製到 ready/
    final_ready_path: Optional[str] = None
    if final_video and os.path.exists(final_video.path):
        ext = os.path.splitext(final_video.path)[1] or ".mp4"
        final_ready_path = os.path.join(ready_dir, f"final{ext}")
        shutil.copy2(final_video.path, final_ready_path)

    # 封面複製到 ready/
    cover_ready_path = os.path.join(ready_dir, "cover.jpg")
    if os.path.exists(cover_path):
        shutil.copy2(cover_path, cover_ready_path)

    # 寫 cover Asset
    db.add(Asset(
        id=str(uuid.uuid4()),
        job_id=job.id,
        type="cover",
        variant_index=0,
        path=cover_path,
        is_winner=True,
        status="selected",
    ))
    await db.commit()

    # 通知
    await _notify(job)

    logger.info("S-017 package done: job=%s ready=%s", job.id, ready_dir)
    return True


# ─────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────

def _find_font() -> Optional[str]:
    for p in _FONT_CANDIDATES:
        if os.path.exists(p):
            return p
    return None


def _make_cover(src_path: str, dest_path: str, text: str, dna: Optional[DnaScript]) -> None:
    """Pillow：冠軍圖疊半透明底條 + 標題文字 → cover.jpg。"""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        logger.warning("S-017 cover: Pillow not available, skipping cover")
        return

    try:
        img = Image.open(src_path).convert("RGB")
    except Exception as e:
        logger.warning("S-017 cover: cannot open image %s: %s", src_path, e)
        _make_cover_blank(dest_path, text)
        return

    # 調整為 YouTube 縮圖尺寸（1280×720）
    img = img.resize((1280, 720), Image.LANCZOS)
    w, h = img.size

    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # 底部漸層條（視覺重心）
    bar_h = 160
    draw.rectangle([0, h - bar_h, w, h], fill=(0, 0, 0, 180))

    font_path = _find_font()
    title_font_size = 56
    sub_font_size = 32

    try:
        title_font = ImageFont.truetype(font_path, title_font_size) if font_path else ImageFont.load_default()
        sub_font = ImageFont.truetype(font_path, sub_font_size) if font_path else ImageFont.load_default()
    except Exception:
        title_font = ImageFont.load_default()
        sub_font = ImageFont.load_default()

    # 主標題
    _draw_centered_text(draw, text, title_font, w, h - bar_h + 20, (255, 255, 255, 255))

    # 副標題（曲風/情緒）
    sub_text = ""
    if dna:
        parts = []
        if dna.mood:
            parts.append(dna.mood)
        if dna.bpm:
            parts.append(f"{dna.bpm} BPM")
        sub_text = "  ·  ".join(parts)
    if sub_text:
        _draw_centered_text(draw, sub_text, sub_font, w, h - bar_h + 90, (200, 200, 200, 220))

    # 合成
    base = img.convert("RGBA")
    combined = Image.alpha_composite(base, overlay).convert("RGB")
    combined.save(dest_path, "JPEG", quality=92)


def _make_cover_blank(dest_path: str, text: str) -> None:
    """沒有冠軍圖時生成純黑封面。"""
    try:
        from PIL import Image, ImageDraw, ImageFont
        img = Image.new("RGB", (1280, 720), (20, 20, 20))
        draw = ImageDraw.Draw(img)
        font_path = _find_font()
        try:
            font = ImageFont.truetype(font_path, 56) if font_path else ImageFont.load_default()
        except Exception:
            font = ImageFont.load_default()
        _draw_centered_text(draw, text, font, 1280, 280, (255, 255, 255))
        img.save(dest_path, "JPEG", quality=92)
    except Exception as e:
        logger.warning("S-017 cover blank: %s", e)


def _draw_centered_text(draw, text: str, font, img_w: int, y: int, fill) -> None:
    try:
        bbox = draw.textbbox((0, 0), text, font=font)
        tw = bbox[2] - bbox[0]
    except AttributeError:
        tw, _ = font.getsize(text)
    x = max(20, (img_w - tw) // 2)
    draw.text((x, y), text, font=font, fill=fill)


async def _notify(job: VideoJob) -> None:
    """觸發 n8n webhook 或 Telegram 通知（選填，失敗不阻斷流程）。"""
    payload = {
        "job_id": job.id,
        "title": job.title,
        "event": "ready_for_upload",
        "project_dir": job.project_dir,
    }

    if settings.n8n_webhook_url:
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                await client.post(settings.n8n_webhook_url, json=payload)
            logger.info("S-017 notify: n8n webhook sent for job %s", job.id)
        except Exception as e:
            logger.warning("S-017 notify: n8n webhook failed: %s", e)

    if settings.telegram_bot_token:
        # Telegram 通知只在設定了 TELEGRAM_CHAT_ID 時發送
        chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
        if chat_id:
            try:
                msg = f"✅ BGM Factory\n任務 {job.id} 完成待上傳\n{job.title}"
                async with httpx.AsyncClient(timeout=10.0) as client:
                    await client.post(
                        f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage",
                        json={"chat_id": chat_id, "text": msg},
                    )
                logger.info("S-017 notify: Telegram sent for job %s", job.id)
            except Exception as e:
                logger.warning("S-017 notify: Telegram failed: %s", e)
