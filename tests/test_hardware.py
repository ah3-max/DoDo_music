"""
硬體取樣／彙整單元測（S-026 Unit C / FR-070 / FR-071 / D-026 / D-027）。

補回 commit 933e2d4 訊息聲稱「_aggregate 分桶邏輯已單元驗證」但全庫零測試的缺口
（追蹤：docs/2026-06-19_S-026-收尾追蹤-K線與aggregate測試補做.md 缺口②）。

涵蓋 orchestrator/api/hardware.py：
  - _aggregate：窗外丟棄、同桶聚合 avg/min/max、桶時間戳(ISO/UTC)、GPU 依 index 分組、
    缺 GPU 不拋、temp 取桶內 max(刻意看峰值)、vram_pct 取平均、單點桶、空 rows
  - GPU util 改回 {avg,min,max}（gap①：供前端 K 線高低範圍）的行為鎖定
  - _GRAN 五粒度 (桶寬,桶數) 與窗長
  - sample_and_store：寫一列 + 發出保留窗裁剪 delete（mock，恆跑）；
    真 PG 裁剪舊樣本（需 TEST_DATABASE_URL，否則 skip，比照 test_bench）

純彙整邏輯不需 DB；retention 整合測試靠 db fixture。
"""
import os
import types
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.sql.dml import Delete

from orchestrator.api import hardware as H
from orchestrator.api.hardware import _GRAN, _aggregate
from orchestrator.models.db import Base, HardwareSample

TEST_DB = os.environ.get("TEST_DATABASE_URL")

# 固定 epoch，讓分桶測試完全決定性（不依賴 wall-clock）
NOW = 1_700_000_000.0


def _row(ts_epoch: float, cpu: float, ram: float, gpus=None):
    """假 HardwareSample 列：_aggregate 只用 .ts / .cpu_pct / .ram_pct / .gpus。"""
    return types.SimpleNamespace(
        ts=datetime.fromtimestamp(ts_epoch, timezone.utc),
        cpu_pct=cpu,
        ram_pct=ram,
        gpus=gpus if gpus is not None else [],
    )


def _gpu(index, util, *, vram_used=0, vram_total=0, temp=0, name="GPU"):
    """一筆原始 GPU 讀數（_sample_hardware 的 shape）。"""
    return {
        "index": index, "name": name, "util_pct": util,
        "vram_used_mb": vram_used, "vram_total_mb": vram_total, "temp_c": temp,
    }


# ──────────────────────────────────────────────────────────────────────────
# _aggregate（純彙整，不需 DB）
# ──────────────────────────────────────────────────────────────────────────

def test_aggregate_empty_rows_returns_empty():
    assert _aggregate([], 60, 10, NOW) == []


def test_aggregate_drops_out_of_window():
    """視窗 [start, NOW) → 桶 index 0..n-1；早於 start、未來、以及 NOW 邊界(bi=n) 皆丟。"""
    bucket, n = 60, 10
    start = NOW - bucket * n
    rows = [
        _row(start - 1, 50, 50),        # 早於視窗 → bi<0 → 丟
        _row(NOW, 50, 50),              # bi = n(=10) → >=n → 丟（now 邊界排除）
        _row(NOW + 100, 50, 50),        # 未來 → 丟
        _row(start + 30, 11, 22),       # bi=0 → 留
    ]
    series = _aggregate(rows, bucket, n, NOW)
    assert len(series) == 1
    assert series[0]["cpu"]["avg"] == 11.0
    assert series[0]["ram"]["avg"] == 22.0


def test_aggregate_same_bucket_avg_min_max():
    """同桶多樣本：cpu/ram 用 _stat 算 avg(算術平均)/min/max。"""
    bucket, n = 60, 10
    start = NOW - bucket * n
    base = start + 5 * 60  # 落在 bi=5
    rows = [
        _row(base + 1, 10, 40),
        _row(base + 20, 30, 60),
        _row(base + 40, 20, 50),
    ]
    series = _aggregate(rows, bucket, n, NOW)
    assert len(series) == 1
    assert series[0]["cpu"] == {"avg": 20.0, "min": 10.0, "max": 30.0}
    assert series[0]["ram"] == {"avg": 50.0, "min": 40.0, "max": 60.0}


def test_aggregate_bucket_timestamp_is_iso_utc():
    """桶時間戳 t == start + bi*bucket_secs，且為 ISO/UTC。"""
    bucket, n = 1800, 48
    start = NOW - bucket * n
    bi = 7
    series = _aggregate([_row(start + bi * bucket + 10, 50, 50)], bucket, n, NOW)
    assert len(series) == 1
    expected = datetime.fromtimestamp(start + bi * bucket, timezone.utc).isoformat()
    assert series[0]["t"] == expected
    assert series[0]["t"].endswith("+00:00")  # UTC


def test_aggregate_gpu_grouped_by_index_with_util_range():
    """GPU 依 index 分組排序；util 回 {avg,min,max}（gap①：K 線高低範圍）。"""
    bucket, n = 60, 10
    start = NOW - bucket * n
    base = start + 60  # bi=1
    rows = [
        _row(base + 1, 0, 0, [_gpu(0, 10, name="A"), _gpu(1, 80, name="B")]),
        _row(base + 15, 0, 0, [_gpu(0, 30, name="A"), _gpu(1, 60, name="B")]),
    ]
    gpus = _aggregate(rows, bucket, n, NOW)[0]["gpus"]
    assert [g["index"] for g in gpus] == [0, 1]
    assert gpus[0]["name"] == "A"
    assert gpus[0]["util"] == {"avg": 20.0, "min": 10.0, "max": 30.0}
    assert gpus[1]["util"] == {"avg": 70.0, "min": 60.0, "max": 80.0}


def test_aggregate_missing_gpu_bucket_does_not_raise():
    """某桶樣本無 GPU 讀數（nvidia-smi 無輸出）→ gpus=[]，不拋例外。"""
    bucket, n = 60, 10
    start = NOW - bucket * n
    series = _aggregate([_row(start + 30, 12, 34, gpus=[])], bucket, n, NOW)
    assert series[0]["gpus"] == []


def test_aggregate_gpu_temp_is_max_vram_is_avg():
    """temp 取桶內 max（刻意看峰值，非 avg）、vram_pct 取平均 —— 鎖定行為避免日後誤改。"""
    bucket, n = 60, 10
    start = NOW - bucket * n
    base = start + 60
    rows = [
        _row(base + 1, 0, 0, [_gpu(0, 50, vram_used=2000, vram_total=8000, temp=50)]),
        _row(base + 15, 0, 0, [_gpu(0, 50, vram_used=6000, vram_total=8000, temp=70)]),
    ]
    g = _aggregate(rows, bucket, n, NOW)[0]["gpus"][0]
    assert g["temp"] == 70.0       # max(50,70)，非 avg 60
    assert g["vram_pct"] == 50.0   # avg(25%, 75%)


def test_aggregate_single_point_bucket_min_eq_max_eq_avg():
    """單點桶：min==max==avg（前端單點不破版的前提）。"""
    bucket, n = 60, 10
    start = NOW - bucket * n
    s = _aggregate([_row(start + 30, 42, 7, [_gpu(0, 42)])], bucket, n, NOW)[0]
    assert s["cpu"] == {"avg": 42.0, "min": 42.0, "max": 42.0}
    assert s["gpus"][0]["util"] == {"avg": 42.0, "min": 42.0, "max": 42.0}


def test_aggregate_buckets_sorted_by_time():
    """多桶輸出依時間（bucket index）遞增排序。"""
    bucket, n = 60, 10
    start = NOW - bucket * n
    rows = [
        _row(start + 8 * 60 + 1, 80, 80),   # bi=8
        _row(start + 2 * 60 + 1, 20, 20),   # bi=2
        _row(start + 5 * 60 + 1, 50, 50),   # bi=5
    ]
    series = _aggregate(rows, bucket, n, NOW)
    ts = [s["t"] for s in series]
    assert ts == sorted(ts)
    assert [s["cpu"]["avg"] for s in series] == [20.0, 50.0, 80.0]


# ──────────────────────────────────────────────────────────────────────────
# _GRAN 粒度對照
# ──────────────────────────────────────────────────────────────────────────

def test_gran_table_locked():
    assert _GRAN == {
        "30m": (1800, 48),
        "1h":  (3600, 48),
        "1d":  (86400, 30),
        "1w":  (604800, 26),
        "1mo": (2592000, 12),
    }
    # 窗長 = 桶寬 × 桶數，符合註解語意
    assert _GRAN["30m"][0] * _GRAN["30m"][1] == 86400      # 24 小時
    assert _GRAN["1h"][0] * _GRAN["1h"][1] == 172800       # 2 天
    assert _GRAN["1d"][0] * _GRAN["1d"][1] == 2592000      # 30 天


# ──────────────────────────────────────────────────────────────────────────
# sample_and_store：寫入 + 保留窗裁剪
# ──────────────────────────────────────────────────────────────────────────

class _FakeSession:
    """記錄 add/execute/commit 呼叫的假 AsyncSession（不需真 DB）。"""

    def __init__(self):
        self.added = []
        self.executed = []
        self.committed = 0

    def add(self, obj):
        self.added.append(obj)

    async def execute(self, stmt):
        self.executed.append(stmt)
        return None

    async def commit(self):
        self.committed += 1


@pytest.mark.asyncio
async def test_sample_and_store_writes_row_and_issues_retention_delete(monkeypatch):
    fake = {
        "cpu_pct": 12.5, "ram_pct": 33.0,
        "gpus": [{"index": 0, "name": "X", "util_pct": 5.0}],
        "sampled_at": NOW,
    }

    async def fake_sample():
        return fake

    monkeypatch.setattr(H, "_sample_hardware", fake_sample)

    sess = _FakeSession()
    await H.sample_and_store(sess)

    # 寫入一列 HardwareSample，欄位來自取樣
    assert len(sess.added) == 1
    row = sess.added[0]
    assert isinstance(row, HardwareSample)
    assert row.cpu_pct == 12.5 and row.ram_pct == 33.0
    assert row.gpus == fake["gpus"]
    # 發出一筆對 hardware_sample 的保留窗裁剪 delete，並 commit
    assert len(sess.executed) == 1
    stmt = sess.executed[0]
    assert isinstance(stmt, Delete)
    assert stmt.table.name == "hardware_sample"
    assert sess.committed == 1


# ──────────────────────────────────────────────────────────────────────────
# _sample_node：節點 /system_stats 解析（Part 3 / D-B / FR-070）
# ──────────────────────────────────────────────────────────────────────────

class _FakeComfy:
    """假 comfy client：system_stats 回固定 stats 或拋例外（模擬離線）。"""

    def __init__(self, stats=None, raise_exc=None):
        self._stats = stats
        self._raise = raise_exc

    async def system_stats(self, endpoint, timeout=5.0):
        if self._raise is not None:
            raise self._raise
        return self._stats


def _node(name="工作站A", endpoint="http://n:8188", latency=120.0):
    return types.SimpleNamespace(
        name=name, endpoint=endpoint, kind="comfyui", last_latency_ms=latency,
    )


@pytest.mark.asyncio
async def test_sample_node_parses_vram_util_temp_na():
    """devices VRAM(bytes)→MB；ComfyUI 不回 util/temp → 誠實 None；帶 latency。"""
    stats = {"devices": [
        {"index": 0, "name": "RTX 4090", "type": "cuda",
         "vram_total": 24576 * 1048576, "vram_free": 12288 * 1048576},
    ]}
    entry = await H._sample_node(_FakeComfy(stats=stats), _node())
    assert entry["online"] is True
    assert entry["latency_ms"] == 120.0
    g = entry["gpus"][0]
    assert g["index"] == 0 and g["name"] == "RTX 4090"
    assert g["util_pct"] is None and g["temp_c"] is None   # 不假裝有值
    assert g["vram_total_mb"] == 24576.0
    assert g["vram_used_mb"] == 12288.0                    # total - free


@pytest.mark.asyncio
async def test_sample_node_offline_not_online_no_gpus():
    """節點離線/逾時 → online=False、gpus=[]，不拋（不卡 UI）；latency 仍透出。"""
    entry = await H._sample_node(
        _FakeComfy(raise_exc=RuntimeError("conn refused")), _node(latency=None)
    )
    assert entry["online"] is False and entry["gpus"] == []
    assert entry["latency_ms"] is None
    assert entry["name"] == "工作站A" and entry["endpoint"] == "http://n:8188"


# ──────────────────────────────────────────────────────────────────────────
# 需真 PG：保留窗裁剪實際刪除（無 TEST_DATABASE_URL 則 skip，比照 test_bench）
# ──────────────────────────────────────────────────────────────────────────

@pytest_asyncio.fixture
async def db():
    if not TEST_DB:
        pytest.skip("需 TEST_DATABASE_URL（throwaway Postgres 16）才跑硬體 retention 整合測試")
    engine = create_async_engine(TEST_DB)
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    async with Session() as s:
        yield s
    await engine.dispose()


@pytest.mark.asyncio
async def test_sample_and_store_trims_beyond_retention(db, monkeypatch):
    now = datetime.now(timezone.utc)
    old = HardwareSample(cpu_pct=1.0, ram_pct=1.0, gpus=[],
                         ts=now - timedelta(days=H.HW_RETENTION_DAYS + 1))
    fresh = HardwareSample(cpu_pct=2.0, ram_pct=2.0, gpus=[],
                           ts=now - timedelta(days=1))
    db.add_all([old, fresh])
    await db.commit()

    async def fake_sample():
        return {"cpu_pct": 3.0, "ram_pct": 3.0, "gpus": [], "sampled_at": 0}

    monkeypatch.setattr(H, "_sample_hardware", fake_sample)

    await H.sample_and_store(db)

    rows = (await db.execute(select(HardwareSample))).scalars().all()
    assert sorted(r.cpu_pct for r in rows) == [2.0, 3.0]   # old(1) 被裁剪；fresh(2)+新樣(3) 留
    assert all(r.ts >= now - timedelta(days=H.HW_RETENTION_DAYS) for r in rows)
