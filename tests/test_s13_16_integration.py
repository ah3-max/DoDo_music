"""
S-013~016 mock-ComfyUI 整合測試（B1 arg-level + B2 ffmpeg-real）。

⚠️ 執行條件：
  - B1（本檔多數）：需環境變數 TEST_DATABASE_URL 指向一個**可丟棄的 Postgres 16**
    （見 dev-log/2026-06-06_migration-0002-awaiting-enum.md 的 throwaway PG 流程）。
    未設則整檔 skip。
  - B2（ffmpeg-real）：另需系統有 ffmpeg。

⚠️ 誠實聲明（給接手者）：
  作者無 TEST_DATABASE_URL 環境，**這些測試尚未實跑驗證過**，只確認可被 pytest 收集且正確 skip。
  請在真 PG 上跑一次；asserts 可能需依實際 workflow / 產物微調（已標 TODO）。
  這正是要補的「讓 S-013~016 真的走一遍」的關卡。

跑法範例：
  docker run -d --rm --name bgm_test_pg -e POSTGRES_PASSWORD=pw -e POSTGRES_DB=t \
      -p 15432:5432 postgres:16-alpine
  TEST_DATABASE_URL=postgresql+asyncpg://postgres:pw@localhost:15432/t \
      .venv/bin/python -m pytest tests/test_s13_16_integration.py -v
"""
import os
import shutil

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from orchestrator.models.db import Asset, Base
from orchestrator.services import music as M
from orchestrator.services import video as V
from tests.support_s13_16 import (
    FakeComfy, FakeLLM, install_service_fakes, make_job, seed_all_routing,
    seed_library, seed_provider_and_roles, uid, write_noise_png,
)

TEST_DB = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not TEST_DB, reason="需 TEST_DATABASE_URL（throwaway Postgres 16）才跑整合測試"
)


# ──────────────────────────────────────────────────────────────────────────
# 測試 DB fixture
# ──────────────────────────────────────────────────────────────────────────

@pytest_asyncio.fixture
async def db():
    """每個測試一個全新乾淨 schema。

    用 `DROP SCHEMA public CASCADE` 重建，而非 `Base.metadata.drop_all`：
    後者會因 video_job ↔ dna_script 的**循環 FK** 無法排序而炸
    （dev-log 2026-06-06 G2 記過的 sort cycle）；CASCADE 也一併清掉殘留的
    ENUM 型別，避免重跑時 create_all 報 'type already exists'。
    """
    engine = create_async_engine(TEST_DB)
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    async with Session() as s:
        yield s
    await engine.dispose()


async def _setup(db, tmp_path, stage):
    """共同 seed：庫 + Provider/角色 + 三條路由 + job(+DNA)。回傳設好 stage 的 job。"""
    lib = await seed_library(db, str(tmp_path / "lib"))
    await seed_provider_and_roles(db)
    await seed_all_routing(db)
    proj = str(tmp_path / "proj")
    os.makedirs(proj, exist_ok=True)
    job = await make_job(db, lib.id, proj)
    job.stage = stage
    await db.commit()
    return job


# ──────────────────────────────────────────────────────────────────────────
# B1 — S-013 生圖選圖
# ──────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_image_stage_produces_5_candidates_and_one_winner(db, tmp_path, monkeypatch):
    job = await _setup(db, tmp_path, stage=2)
    install_service_fakes(
        monkeypatch, "orchestrator.services.video",
        comfy=FakeComfy(),
        llm=FakeLLM({"評審": '{"scores": [{"index": 0, "total": 8.0}], "winner_index": 0}'}),
    )

    assert await V.run_image_stage(job, db) is True

    imgs = (await db.execute(
        select(Asset).where(Asset.job_id == job.id, Asset.type == "image")
    )).scalars().all()
    assert len(imgs) == 5                      # IMAGE_CANDIDATES
    assert sum(1 for a in imgs if a.is_winner) == 1


# ──────────────────────────────────────────────────────────────────────────
# B1 — S-014 圖生影片（守 D-010/D-011/NG-009 不變式 + 相似幀 fail-open D2）
# ──────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_video_stage_assembles_with_only_endpoint_fades(db, tmp_path, monkeypatch):
    job = await _setup(db, tmp_path, stage=3)
    # 先放一張冠軍圖（真實檔，供 upload_image 讀）
    img_path = write_noise_png(str(tmp_path / "proj" / "candidates" / "winner.png"))
    db.add(Asset(id=uid(), job_id=job.id, type="image", variant_index=0,
                 path=img_path, is_winner=True, status="selected"))
    await db.commit()

    ffmpeg_calls = []
    install_service_fakes(monkeypatch, "orchestrator.services.video",
                          comfy=FakeComfy(), llm=FakeLLM(), ffmpeg_calls=ffmpeg_calls)
    monkeypatch.setattr(V, "VIDEO_MODE", "wan")   # 本測驗 img2video 路徑（D-043 預設已改 static）
    monkeypatch.setattr(V, "_check_frame_similarity", lambda _p: _coro(0.95))

    assert await V.run_video_stage(job, db) is True

    vids = (await db.execute(select(Asset).where(
        Asset.job_id == job.id, Asset.type == "video", Asset.is_winner.is_(True),
    ))).scalars().all()
    assert len(vids) == 1

    # 不變式：傳給 ffmpeg 的參數裡，淡化只出現在最終整片（fade=t=in / fade=t=out），
    # loop concat 用 -c copy（硬切），片段間不得有交叉淡化。
    flat = [" ".join(a) for a in ffmpeg_calls]
    assert any("fade=t=in" in s and "fade=t=out" in s for s in flat)   # 整片頭尾淡化
    assert any("-c copy" in s for s in flat)                            # 硬切循環
    # TODO: 視實作再加「片段間無 xfade/acrossfade」的反向斷言


@pytest.mark.asyncio
async def test_video_stage_rejects_low_frame_similarity(db, tmp_path, monkeypatch):
    """D2：相似幀低於門檻時必須回 False（不可硬切出可見接縫）。"""
    job = await _setup(db, tmp_path, stage=3)
    img_path = write_noise_png(str(tmp_path / "proj" / "candidates" / "winner.png"))
    db.add(Asset(id=uid(), job_id=job.id, type="image", variant_index=0,
                 path=img_path, is_winner=True, status="selected"))
    await db.commit()

    install_service_fakes(monkeypatch, "orchestrator.services.video",
                          comfy=FakeComfy(), llm=FakeLLM())
    monkeypatch.setattr(V, "VIDEO_MODE", "wan")   # static 模式相似度恆 1.0，本測需 wan 路徑
    monkeypatch.setattr(V, "_check_frame_similarity", lambda _p: _coro(0.10))  # < 0.80

    assert await V.run_video_stage(job, db) is False


@pytest.mark.asyncio
async def test_video_stage_static_skips_comfy(db, tmp_path, monkeypatch):
    """D-043：static 模式不叫 ComfyUI（upload_image 不被呼叫）、相似度恆過、仍組出成片。"""
    job = await _setup(db, tmp_path, stage=3)
    img_path = write_noise_png(str(tmp_path / "proj" / "candidates" / "winner.png"))
    db.add(Asset(id=uid(), job_id=job.id, type="image", variant_index=0,
                 path=img_path, is_winner=True, status="selected"))
    await db.commit()

    class _GuardComfy(FakeComfy):
        async def upload_image(self, endpoint, file_path):
            raise AssertionError("static 模式不應呼叫 ComfyUI upload_image")

        async def submit_and_fetch(self, *a, **k):
            raise AssertionError("static 模式不應呼叫 ComfyUI submit_and_fetch")

    ffmpeg_calls = []
    install_service_fakes(monkeypatch, "orchestrator.services.video",
                          comfy=_GuardComfy(), llm=FakeLLM(), ffmpeg_calls=ffmpeg_calls)
    monkeypatch.setattr(V, "VIDEO_MODE", "static")
    # 不 monkeypatch _check_frame_similarity：static 分支應直接用 1.0，不會呼叫它。

    assert await V.run_video_stage(job, db) is True

    vids = (await db.execute(select(Asset).where(
        Asset.job_id == job.id, Asset.type == "video", Asset.is_winner.is_(True),
    ))).scalars().all()
    assert len(vids) == 1
    # _make_static_clip 有下 -loop 1 的 ffmpeg 指令
    assert any("-loop" in a and "1" in a for a in ffmpeg_calls)


@pytest.mark.asyncio
async def test_video_stage_resolves_default_captions(db, tmp_path, monkeypatch):
    """G-04：DNA 無字卡時主流程也套預設（intro=job.title、outro=致謝），不再空字卡。"""
    lib = await seed_library(db, str(tmp_path / "lib"))
    await seed_provider_and_roles(db)
    await seed_all_routing(db)
    proj = str(tmp_path / "proj")
    os.makedirs(proj, exist_ok=True)
    job = await make_job(db, lib.id, proj, captions={})       # 無字卡
    job.stage = 3
    await db.commit()

    img_path = write_noise_png(str(tmp_path / "proj" / "candidates" / "winner.png"))
    db.add(Asset(id=uid(), job_id=job.id, type="image", variant_index=0,
                 path=img_path, is_winner=True, status="selected"))
    await db.commit()

    seen = {}

    async def _cap_assemble(clip, secs, out, intro_text="", outro_text=""):
        seen["intro"], seen["outro"] = intro_text, outro_text
        open(out, "wb").close()
        return True

    install_service_fakes(monkeypatch, "orchestrator.services.video",
                          comfy=FakeComfy(), llm=FakeLLM())
    monkeypatch.setattr(V, "VIDEO_MODE", "static")
    monkeypatch.setattr(V, "_assemble_video", _cap_assemble)

    assert await V.run_video_stage(job, db) is True
    assert seen["intro"] == job.title                    # 缺 intro → 任務標題
    assert seen["outro"] == "Thanks for listening"       # 缺 outro → 固定致謝


# ──────────────────────────────────────────────────────────────────────────
# B1 — S-015/016 音樂製作 + 編排 + 音影合成（D1 修補後應能跑通）
# ──────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_music_stage_picks_anchor_and_mixes_final(db, tmp_path, monkeypatch):
    job = await _setup(db, tmp_path, stage=4)
    # 先放一支底片（S-014 產物），run_music_stage 會讀它做音影合成
    vid_path = os.path.join(tmp_path, "proj", "selected", "base_video.mp4")
    os.makedirs(os.path.dirname(vid_path), exist_ok=True)
    with open(vid_path, "wb") as f:
        f.write(b"\x00" * 2048)
    db.add(Asset(id=uid(), job_id=job.id, type="video", variant_index=0,
                 path=vid_path, is_winner=True, status="selected"))
    await db.commit()

    install_service_fakes(
        monkeypatch, "orchestrator.services.music",
        comfy=FakeComfy(),
        llm=FakeLLM({"製作人": '{"key":"C","tempo_bpm":72,"instrumentation":["piano"],"mood":"calm"}'}),
    )
    # 候選是假 PNG，librosa 讀不了 → 必須 mock QC 給一個合格錨點，否則必回 False
    async def _fake_qc(path, anchor_bpm=None, thresholds=None):
        return {"key": "C", "bpm": 72.0, "lufs": -14.0, "clipping": False,
                "silence": False, "loop_score": 0.9,
                "deviation_from_anchor": None, "passed": True}
    monkeypatch.setattr(M, "run_audio_qc", _fake_qc)

    assert await M.run_music_stage(job, db) is True

    # 應產生 final_with_music 的新 video winner；舊底片降級為非 winner
    winners = (await db.execute(select(Asset).where(
        Asset.job_id == job.id, Asset.type == "video", Asset.is_winner.is_(True),
    ))).scalars().all()
    assert len(winners) == 1
    assert "final_with_music" in winners[0].path
    # 也應有被標為錨點的 music asset
    music_winner = (await db.execute(select(Asset).where(
        Asset.job_id == job.id, Asset.type == "music", Asset.is_winner.is_(True),
    ))).scalars().all()
    assert len(music_winner) == 1


# ──────────────────────────────────────────────────────────────────────────
# B2 — ffmpeg-real（產可播成片）：骨架，待接手者實作
# ──────────────────────────────────────────────────────────────────────────

@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="需系統 ffmpeg")
@pytest.mark.asyncio
async def test_video_stage_real_ffmpeg_produces_playable_file(db, tmp_path, monkeypatch):
    """
    TODO（接手者）：用「會產出真實微型媒體」的 FakeComfy 取代預設版，跑真 ffmpeg：
      - 影片候選：ffmpeg -f lavfi -i testsrc=duration=2:size=320x240:rate=10 -pix_fmt yuv420p clip.mp4
      - 音樂候選：ffmpeg -f lavfi -i sine=frequency=220:duration=2 seg.wav
      - 不要 mock run_ffmpeg/run_ffprobe；length_target_min 用很短（如 1）避免太慢。
    斷言：
      - 成片檔存在；ffprobe 讀得到 duration ≈ target；同時含 video + audio stream。
    """
    pytest.skip("B2 待實作：見 docstring 的 ffmpeg lavfi 產生器與斷言")


# ──────────────────────────────────────────────────────────────────────────
# 小工具：把同步值包成 awaitable（給 monkeypatch _check_frame_similarity 用）
# ──────────────────────────────────────────────────────────────────────────

def _coro(value):
    async def _f():
        return value
    return _f()
