"""
比測台後端引擎 services/bench.py 單元測（S-035 / FR-100）。

設計同 test_s13_16_integration：純邏輯用假 ComfyUI，需真 PG 的整合測試靠 db fixture
（無 TEST_DATABASE_URL 則該 fixture skip）。不依賴真模型／PIL／ffmpeg。

涵蓋：
  - 多模型各跑一次 → 1 bench_run + N bench_result(done)，產物落 _bench/<run>/<model>/gen0/
  - 同條件鎖定（同一份 conditions、相同 overrides 套到每個模型）
  - 單模型失敗隔離（一個炸不影響其他，該筆 status=failed）
  - 影片指標復用 _check_frame_similarity（monkeypatch，免依賴真影片）
  - _bench 落點不在任何 project_dir 下（retention 天生不清的單元保證）

失敗/記錄用的假 ComfyUI 自帶於本檔（不改 tests/support_s13_16.py）。
"""
import os

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from orchestrator.config import settings
from orchestrator.models.db import Base, BenchResult, BenchRun
from orchestrator.services import bench as B
from orchestrator.services import video as V
from tests.support_s13_16 import WF_IMAGE, WF_VIDEO

TEST_DB = os.environ.get("TEST_DATABASE_URL")


# ──────────────────────────────────────────────────────────────────────────
# 假 ComfyUI：記錄 overrides（驗同條件鎖定）；可指定 endpoint 失敗（驗失敗隔離）
# ──────────────────────────────────────────────────────────────────────────

class _RecordingComfy:
    def __init__(self, fail_endpoints=None):
        self.calls = []  # [(endpoint, overrides)]
        self._n = 0
        self._fail = set(fail_endpoints or [])

    async def submit_and_fetch(self, endpoint, workflow_json, overrides, dest_dir):
        self.calls.append((endpoint, overrides))
        if endpoint in self._fail:
            raise RuntimeError(f"forced failure for {endpoint}")
        self._n += 1
        os.makedirs(dest_dir, exist_ok=True)
        path = os.path.join(dest_dir, f"out_{self._n:02d}.png")
        with open(path, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n" + b"0" * 64)  # 假 PNG bytes（bench 不檢查圖片內容）
        return [path]

    async def upload_image(self, endpoint, file_path):
        return os.path.basename(file_path)


def _models(*pairs, workflow_json=WF_IMAGE):
    """[(ref, endpoint), ...] → bench.run_bench 的 models 入參。"""
    return [{"ref": r, "endpoint": e, "workflow_json": workflow_json} for r, e in pairs]


# ──────────────────────────────────────────────────────────────────────────
# DB fixture（無 TEST_DATABASE_URL 則 skip；不需 DB 的測試照跑）
# ──────────────────────────────────────────────────────────────────────────

@pytest_asyncio.fixture
async def db():
    if not TEST_DB:
        pytest.skip("需 TEST_DATABASE_URL（throwaway Postgres 16）才跑 bench 整合測試")
    engine = create_async_engine(TEST_DB)
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    async with Session() as s:
        yield s
    await engine.dispose()


# ──────────────────────────────────────────────────────────────────────────
# 不需 DB：落點保證
# ──────────────────────────────────────────────────────────────────────────

def test_make_bench_dir_outside_projects(tmp_path, monkeypatch):
    """_bench 落點在 storage_root/_bench/...，不在任何 project_dir 下 → retention 天生不清。"""
    monkeypatch.setattr(settings, "storage_root", str(tmp_path))
    d = B.make_bench_dir("run-123", "wf-A", gen_index=0)
    assert os.sep + "_bench" + os.sep in d
    assert os.sep + "projects" + os.sep not in d
    assert d.endswith(os.path.join("wf-A", "gen0"))
    assert os.path.isdir(d)


def test_slug_sanitizes_model_ref():
    assert B._slug("wf/abc 123") == "wf_abc_123"
    assert B._slug("") == "model"


# ──────────────────────────────────────────────────────────────────────────
# 需 DB：引擎主流程
# ──────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_run_bench_two_models_each_run_once(db, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_root", str(tmp_path))
    comfy = _RecordingComfy()
    monkeypatch.setattr(B, "get_comfy_client", lambda: comfy)

    models = _models(("wf-A", "http://comfy-a"), ("wf-B", "http://comfy-b"))
    run = await B.run_bench(
        task_type="image", models=models,
        conditions={"prompt": "snowy night", "seed": 42}, db=db,
    )
    await db.commit()

    runs = (await db.execute(select(BenchRun))).scalars().all()
    assert len(runs) == 1 and runs[0].id == run.id

    results = (await db.execute(
        select(BenchResult).where(BenchResult.run_id == run.id)
    )).scalars().all()
    assert len(results) == 2
    assert all(r.status == "done" for r in results)
    assert all(r.elapsed_secs is not None for r in results)
    for r in results:
        assert len(r.output_paths) == 1
        p = r.output_paths[0]
        assert f"{os.sep}_bench{os.sep}{run.id}{os.sep}" in p
        assert f"{os.sep}gen0{os.sep}" in p
        assert os.path.exists(p)


@pytest.mark.asyncio
async def test_conditions_locked_same_overrides_for_all(db, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_root", str(tmp_path))
    comfy = _RecordingComfy()
    monkeypatch.setattr(B, "get_comfy_client", lambda: comfy)

    cond = {"prompt": "lofi rain", "seed": 7}
    run = await B.run_bench(
        task_type="image",
        models=_models(("A", "http://a"), ("B", "http://b")),
        conditions=cond, db=db,
    )
    await db.commit()

    # 條件入庫，且兩模型收到「相同」overrides（同一份 conditions 套到每個 → 相同條件比對）
    assert run.conditions == cond
    assert len(comfy.calls) == 2
    ov_a, ov_b = comfy.calls[0][1], comfy.calls[1][1]
    assert ov_a == ov_b
    assert any(body.get("inputs", {}).get("seed") == 7 for body in ov_a.values())


@pytest.mark.asyncio
async def test_single_model_failure_isolated(db, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_root", str(tmp_path))
    comfy = _RecordingComfy(fail_endpoints=["http://b"])
    monkeypatch.setattr(B, "get_comfy_client", lambda: comfy)

    run = await B.run_bench(
        task_type="image",
        models=_models(("A", "http://a"), ("B", "http://b")),
        conditions={"seed": 1}, db=db,
    )
    await db.commit()

    results = {
        r.model_ref: r for r in (await db.execute(
            select(BenchResult).where(BenchResult.run_id == run.id)
        )).scalars().all()
    }
    assert results["A"].status == "done"
    assert results["B"].status == "failed"        # 一個失敗
    assert "error" in results["B"].metrics
    assert results["A"].output_paths              # 其他仍正常產出（隔離）


@pytest.mark.asyncio
async def test_video_metrics_uses_frame_similarity(db, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_root", str(tmp_path))
    comfy = _RecordingComfy()
    monkeypatch.setattr(B, "get_comfy_client", lambda: comfy)

    async def _fake_similarity(path):
        return 0.93

    monkeypatch.setattr(V, "_check_frame_similarity", _fake_similarity)

    run = await B.run_bench(
        task_type="video",
        models=_models(("wan", "http://a"), workflow_json=WF_VIDEO),
        conditions={"first_frame": "/tmp/first.png", "seed": 5}, db=db,
    )
    await db.commit()

    r = (await db.execute(
        select(BenchResult).where(BenchResult.run_id == run.id)
    )).scalar_one()
    assert r.status == "done"
    assert r.metrics["frame_similarity"] == 0.93
    assert r.metrics["similarity_threshold"] == V.SIMILARITY_THRESHOLD


@pytest.mark.asyncio
async def test_intel_not_implemented(db, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_root", str(tmp_path))
    monkeypatch.setattr(B, "get_comfy_client", lambda: _RecordingComfy())
    with pytest.raises(NotImplementedError):
        await B.run_bench(task_type="intel", models=[], conditions={}, db=db)
