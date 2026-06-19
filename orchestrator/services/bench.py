"""
比測台 / 統一實驗平台 — 後端比測引擎（S-035 / FR-100）。

產線旁路工具：對多個生成模型用「相同條件」各跑一次 → 落 storage/_bench/ →
算指標 → 寫 bench_run/bench_result。**不是七階段的第八站，主迴圈不撈。**

設計重點：
  - 同條件鎖定：呼叫端傳入一組 conditions（seed/prompt/首幀…），原封套到每個模型，
    這是「相同條件比對」的落地點。
  - 復用既有原語（不重造）：
      * comfy.submit_and_fetch  提交→等待→取回本機（HTTP /view，D-030）
      * video._build_*_overrides  節點契約（塞 prompt/seed/首幀）
      * video._check_frame_similarity  影片首尾相似度（0~1）
  - 單模型失敗隔離：一個模型炸不影響其他（該筆 status=failed，續跑下一個）。
  - 落點 storage/_bench/<run_id>/<model>/genN/：不綁 library、不進 projects/、
    不登記為 Asset → retention（D-034）天生 walk 不到、不清（見 services/retention.py）。
  - winner_ref/note 不自動填（D-E：只給建議、人工決策；後續 API/UI 處理）。

可測性：module-level get_comfy_client（同 services/video.py 慣例），
  便於 tests.support_s13_16.install_service_fakes 注入 FakeComfy。

範圍（S-035）：image/video/music 三類生成比測。
  intel（選材情報＝大腦 LLM 比測）屬 S-041，本版 NotImplementedError。
"""
import logging
import os
import re
import time

from sqlalchemy.ext.asyncio import AsyncSession  # noqa: F401  (型別註記用)

from orchestrator.clients.comfy import get_comfy_client
from orchestrator.config import settings
from orchestrator.models.db import BenchResult, BenchRun
from orchestrator.services import video as _video

logger = logging.getLogger(__name__)

# 本版支援的生成類（intel＝選材情報 LLM 比測屬 S-041，尚未支援）
_GEN_TASK_TYPES = {"image", "video", "music"}
_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _slug(text: str) -> str:
    """把 model_ref 轉成檔名安全的資料夾名。"""
    s = _SLUG_RE.sub("_", str(text)).strip("_")
    return s or "model"


def make_bench_dir(run_id: str, model_slug: str, gen_index: int = 0) -> str:
    """比測產物落點：{STORAGE_ROOT}/_bench/<run_id>/<model_slug>/gen<N>/。

    不綁 library、不進 projects/、不登記為 Asset → retention（D-034）天生不清。
    自建目錄並回傳路徑（gen 一律建 gen<N> 子夾，預設 gen0，讓 S-040 重生自然擴展）。
    """
    path = os.path.join(
        settings.storage_root, "_bench", run_id, model_slug, f"gen{gen_index}"
    )
    os.makedirs(path, exist_ok=True)
    return path


def _merge_overrides(*dicts: dict) -> dict:
    """深合併多個 ComfyUI override（{node_id: {"inputs": {...}}}）。"""
    merged: dict = {}
    for d in dicts:
        for nid, body in d.items():
            merged.setdefault(nid, {"inputs": {}})
            merged[nid]["inputs"].update(body.get("inputs", {}))
    return merged


async def _build_overrides(task_type, workflow_json, conditions, comfy, endpoint) -> dict:
    """依 task_type 用共同 conditions 組 prompt_overrides（復用 video.py 的 builder）。"""
    prompt = conditions.get("prompt", "")
    seed = int(conditions.get("seed", 0))
    if task_type in ("image", "music"):
        return _video._build_prompt_overrides(workflow_json, prompt, seed)
    # video：上傳首幀圖 → LoadImage override，並把 seed 塞進 sampler（首=尾循環由 workflow 解，D-005）
    img_ov: dict = {}
    first_frame = conditions.get("first_frame")
    if first_frame:
        filename = await comfy.upload_image(endpoint, first_frame)
        img_ov = _video._build_img2video_overrides(workflow_json, filename)
    seed_ov = _video._build_prompt_overrides(workflow_json, "", seed)  # 無 CLIPTextEncode 時只塞 seed
    return _merge_overrides(img_ov, seed_ov)


async def _compute_metrics(task_type, output_paths) -> dict:
    """第一版指標（S-035）：video 復用首尾相似度；image/music 留待 S-038（評審分/QC）。"""
    metrics: dict = {}
    if task_type == "video" and output_paths:
        # 對照產線 0.80 門檻由前端標紅綠（規劃 §5.2）；production 缺 PIL/ffmpeg 時 fail-closed=0.0
        metrics["frame_similarity"] = await _video._check_frame_similarity(output_paths[0])
        metrics["similarity_threshold"] = _video.SIMILARITY_THRESHOLD
    return metrics


async def run_bench(
    *,
    task_type: str,
    models: list,
    conditions: dict,
    db: AsyncSession,
    input_source: str = "manual",
    input_ref: str = None,
    gen_index: int = 0,
) -> BenchRun:
    """對每個模型用相同 conditions 各跑一次，落 _bench/、算指標、寫 bench_run/result。

    Args:
        task_type:    image | video | music（intel 屬 S-041，本版未實作）。
        models:       [{"ref": str, "endpoint": str, "workflow_json": dict}, ...]
                      由呼叫端從 comfy_workflow 表撈好傳入；引擎不自查 routing（保持純粹易測）。
        conditions:   鎖定的共同條件（seed/prompt/first_frame…）；同一份套到所有模型。
        db:           AsyncSession（呼叫端帶入並負責 commit）。
        input_source: manual | project | trending（project 時 input_ref 帶 job_id，僅已完成 job，D-D）。
        gen_index:    重新生成世代（S-040；本版恆 0）。

    Returns:
        BenchRun（已 flush，含 id）。單模型失敗該筆 status=failed，不中斷其餘。
        winner_ref/note 不自動填（D-E：人工決策）。
    """
    if task_type not in _GEN_TASK_TYPES:
        raise NotImplementedError(
            f"bench task_type={task_type!r} 尚未支援（intel 選材情報比測屬 S-041）"
        )

    run = BenchRun(
        task_type=task_type,
        input_source=input_source,
        input_ref=input_ref,
        conditions=conditions,
    )
    db.add(run)
    await db.flush()  # 取 run.id

    comfy = get_comfy_client()
    for model in models:
        ref, endpoint, workflow_json = model["ref"], model["endpoint"], model["workflow_json"]
        dest = make_bench_dir(run.id, _slug(ref), gen_index)
        t0 = time.monotonic()
        try:
            overrides = await _build_overrides(task_type, workflow_json, conditions, comfy, endpoint)
            paths = await comfy.submit_and_fetch(endpoint, workflow_json, overrides, dest)
            metrics = await _compute_metrics(task_type, paths)
            db.add(BenchResult(
                run_id=run.id, model_ref=ref, gen_index=gen_index,
                output_paths=paths, metrics=metrics,
                elapsed_secs=time.monotonic() - t0, status="done",
            ))
        except Exception as e:  # 單模型失敗隔離：記 failed、續跑下一個（FR-007/008 精神）
            logger.warning("bench: model=%s task=%s failed: %s", ref, task_type, e)
            db.add(BenchResult(
                run_id=run.id, model_ref=ref, gen_index=gen_index,
                output_paths=[], metrics={"error": str(e)},
                elapsed_secs=time.monotonic() - t0, status="failed",
            ))
        await db.flush()

    return run
