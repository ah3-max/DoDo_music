"""
S-013~016 測試共用底座（fakes / seed / 樣本資料）。

給「接手寫測試的人」直接 import 用，不含測試案例本身。
搭配：
  - tests/test_s13_16_unit.py         純邏輯單元測試（不需 DB/ffmpeg/ComfyUI）
  - tests/test_s13_16_integration.py  mock-ComfyUI 整合測試（需 TEST_DATABASE_URL）

設計原則：
  - FakeComfy / FakeLLM 取代真實外部服務，不連網、不需 ComfyUI。
  - seed_* 依 orchestrator/models/db.py 的 NOT NULL / enum 欄位填好，insert 不會炸。
  - install_service_fakes() 一次把某個 service 模組的外部相依（comfy/llm/ffmpeg/ffprobe）換成假的。
"""
import json
import os
import uuid

from orchestrator.models.db import (
    ComfyWorkflow, DnaScript, ModelRole, Provider, RoutingRule,
    StorageLibrary, VideoJob,
)


# ──────────────────────────────────────────────────────────────────────────
# 小工具
# ──────────────────────────────────────────────────────────────────────────

def uid() -> str:
    return str(uuid.uuid4())


def write_noise_png(path: str, side: int = 320) -> str:
    """寫一張 side×side 隨機雜訊 PNG（夠大、>10KB、>256px），讓 _basic_image_filter 通過。"""
    from PIL import Image
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    img = Image.frombytes("RGB", (side, side), os.urandom(side * side * 3))
    img.save(path, "PNG")
    return path


# ──────────────────────────────────────────────────────────────────────────
# 假的外部服務
# ──────────────────────────────────────────────────────────────────────────

class FakeComfy:
    """取代 ComfyClient。每次 submit_and_fetch 在 dest_dir 寫一張雜訊 PNG 並回其路徑。"""

    def __init__(self):
        self._n = 0

    async def submit_and_fetch(self, endpoint, workflow_json, overrides, dest_dir):
        self._n += 1
        path = os.path.join(dest_dir, f"fake_{self._n:02d}.png")
        write_noise_png(path)
        return [path]

    async def upload_image(self, endpoint, file_path):
        return os.path.basename(file_path)


class FakeLLM:
    """取代 LLMClient。依 role 回傳預設 JSON 字串；未設定的 role 回 default。

    用法：
        FakeLLM({"評審": '{"winner_index": 0}', "製作人": '{"key":"C"}'})
        FakeLLM(raise_on=["製作人"])  # 模擬該 role 失敗，測 fallback
    """

    def __init__(self, replies=None, default='{}', raise_on=None):
        self._replies = replies or {}
        self._default = default
        self._raise_on = set(raise_on or [])

    async def chat(self, role, messages, *args, **kwargs):
        if role in self._raise_on:
            raise RuntimeError(f"FakeLLM forced failure for role={role}")
        return self._replies.get(role, self._default)


# ──────────────────────────────────────────────────────────────────────────
# 假的 ffmpeg / ffprobe（給 B1 arg-level 整合測試用）
# ──────────────────────────────────────────────────────────────────────────

# 一份通吃的 ffprobe 輸出：含 duration + 一條 video stream（assemble 會讀 width/height）
PROBE_JSON = json.dumps({
    "format": {"duration": "10.0"},
    "streams": [
        {"codec_type": "video", "width": 1024, "height": 576},
        {"codec_type": "audio"},
    ],
})


def make_fake_ffmpeg(calls=None):
    """回一個 async run_ffmpeg 假函式，回傳 (0, '')；可傳 list 收集呼叫參數供斷言。"""
    async def _fake(*args, timeout=14400.0):
        if calls is not None:
            calls.append(args)
        return 0, ""
    return _fake


def make_fake_ffprobe(probe_json=PROBE_JSON):
    """回一個 async run_ffprobe 假函式，回傳 (0, probe_json, '')。"""
    async def _fake(*args):
        return 0, probe_json, ""
    return _fake


def install_service_fakes(monkeypatch, module, comfy=None, llm=None,
                          ffmpeg_calls=None, probe_json=PROBE_JSON):
    """
    把某個 service 模組（如 orchestrator.services.video / .music）的外部相依換成假的。

    注意 patch 點：service 在模組頂層 `from ... import get_comfy_client / run_ffmpeg / run_ffprobe`，
    所以要 patch「模組自己綁定的名字」，不是來源模組。
    （D1 修補後 music.py 的 run_ffprobe 也已是模組頂層 import，故兩個 service 寫法一致。）
    """
    import importlib
    mod = importlib.import_module(module)
    monkeypatch.setattr(mod, "get_comfy_client", lambda: comfy or FakeComfy())
    monkeypatch.setattr(mod, "get_llm_client", lambda: llm or FakeLLM())
    if hasattr(mod, "run_ffmpeg"):
        monkeypatch.setattr(mod, "run_ffmpeg", make_fake_ffmpeg(ffmpeg_calls))
    if hasattr(mod, "run_ffprobe"):
        monkeypatch.setattr(mod, "run_ffprobe", make_fake_ffprobe(probe_json))


# ──────────────────────────────────────────────────────────────────────────
# 樣本資料
# ──────────────────────────────────────────────────────────────────────────

SAMPLE_VISUAL_STYLE = {
    "setting": "snowy cabin at night",
    "palette": ["deep blue", "warm amber"],
    "motion_elements": ["falling snow", "candle flicker"],
}

SAMPLE_DNA = dict(
    key="C", bpm=72, instruments=["piano", "strings"], mood="calm cozy",
    references=["lofi", "ambient"], visual_style=SAMPLE_VISUAL_STYLE,
    captions={"intro": "冬夜爐火", "outro": "晚安"},
    copy_framework="標題強調時段+情境", atmosphere_to_dynamics={"calm": "soft pp"},
)


# ──────────────────────────────────────────────────────────────────────────
# seed helpers（依 db.py 欄位填好；用於 B1/B2 整合測試的真實 PG）
# ──────────────────────────────────────────────────────────────────────────

# 最小 workflow_json：含各 override builder 會找的節點 class_type
WF_IMAGE = {
    "1": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
    "2": {"class_type": "KSampler", "inputs": {"seed": 0}},
    "9": {"class_type": "SaveImage", "inputs": {}},
}
WF_VIDEO = {
    "1": {"class_type": "LoadImage", "inputs": {"image": ""}},
    "2": {"class_type": "KSampler", "inputs": {}},
    "9": {"class_type": "SaveAnimatedWEBP", "inputs": {}},
}
WF_MUSIC = {
    "1": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
    "9": {"class_type": "SaveAudio", "inputs": {}},
}
_WF_BY_TYPE = {"image": WF_IMAGE, "video": WF_VIDEO, "music": WF_MUSIC}


async def seed_provider_and_roles(db, roles=("評審", "製作人", "文案")):
    """建一個本地（免金鑰）Provider + 指定角色。注意 ModelRole.role 全域唯一。"""
    p = Provider(id=uid(), name=f"local-{uid()[:8]}", endpoint="http://fake-llm:1234",
                 api_key=None, is_active=True, models=["fake-model"])
    db.add(p)
    await db.flush()
    for role in roles:
        db.add(ModelRole(id=uid(), role=role, provider_id=p.id,
                         model="fake-model", is_active=True))
    await db.flush()
    return p


async def seed_routing(db, task_type, endpoint="http://fake-comfy:8188", length_secs=15):
    """為 image/video/music 建 ComfyWorkflow + RoutingRule（genre=NULL 通配）。"""
    wf = ComfyWorkflow(id=uid(), name=f"{task_type}-{uid()[:8]}", task_type=task_type,
                       workflow_json=_WF_BY_TYPE[task_type], model_length_secs=length_secs)
    db.add(wf)
    await db.flush()
    db.add(RoutingRule(id=uid(), task_type=task_type, genre=None,
                       workflow_id=wf.id, endpoint=endpoint, priority=0, is_active=True))
    await db.flush()
    return wf


async def seed_all_routing(db):
    """一次建 image/video/music 三條路由。"""
    for t in ("image", "video", "music"):
        await seed_routing(db, t)


async def seed_library(db, root_path):
    lib = StorageLibrary(id=uid(), label="test-lib", root_path=root_path,
                         priority=0, is_active=True, status="active")
    db.add(lib)
    await db.flush()
    return lib


async def make_job(db, library_id, project_dir, length_target_min=1, **dna_overrides):
    """建 VideoJob（stage 由呼叫端設）+ 對應 DnaScript。回傳 job。

    length_target_min 預設 1 分鐘，讓整合測試的補長迴圈不會太久。
    """
    job_id = f"J-{uid()[:4]}"
    job = VideoJob(id=job_id, title=f"test {job_id}", length_target_min=length_target_min,
                   stage=2, status="render", priority=0, library_id=library_id,
                   project_dir=project_dir, gate_state={})
    db.add(job)
    await db.flush()

    dna_data = dict(SAMPLE_DNA)
    dna_data.update(dna_overrides)
    db.add(DnaScript(id=uid(), job_id=job_id, **dna_data))
    await db.flush()
    return job
