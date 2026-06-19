"""
S-019 保留清理單元測試（FR-016 / FR-063 / D-034 / D-039 逆境）。

純函式（到期、可刪判定、規劃）+ tmp_path 檔案級保護 + FakeDB 串接。
不連真 DB；FakeDB 比照 test_scheduler 的 Fake 風格。
"""
import os
from datetime import datetime, timedelta, timezone

import pytest

from orchestrator.services import retention
from orchestrator.services.retention import (
    _is_deletable_media,
    execute_deletions,
    is_expired,
    plan_deletions,
    run_retention_sweep,
)

NOW = datetime(2026, 6, 18, 4, 0, tzinfo=timezone.utc)


# ── 純函式：到期判定 ──────────────────────────────────────────────────────────

def test_is_expired_boundary():
    up = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)
    # 剛好滿天數（>=）→ 到期
    assert is_expired(up, 17, datetime(2026, 6, 18, 0, 0, tzinfo=timezone.utc)) is True
    # 差一秒未滿 → 未到期
    assert is_expired(up, 17, datetime(2026, 6, 17, 23, 59, 59, tzinfo=timezone.utc)) is False
    # 已超過 → 到期
    assert is_expired(up, 2, NOW) is True


def test_is_expired_uploaded_none():
    # FR-063：未標上傳完成一律不清
    assert is_expired(None, 0, NOW) is False
    assert is_expired(None, 30, NOW) is False


# ── 純函式：可刪媒體判定 ──────────────────────────────────────────────────────

@pytest.mark.parametrize("name,expected", [
    ("final.mp4", True),
    ("candidate_03.png", True),
    ("inter.wav", True),
    ("clip.MOV", True),          # 副檔名大小寫不敏感
    ("cover.jpg", False),        # 受保護檔名（即使是媒體）
    ("title.txt", False),        # 文案
    ("tags.txt", False),
    ("copy.json", False),        # 中繼資料
    ("job.json", False),
    ("notes.md", False),         # 非媒體 → 不刪
    ("README", False),           # 無副檔名 → 不刪
])
def test_is_deletable_media(name, expected):
    assert _is_deletable_media(name) is expected


def test_is_deletable_media_path_basename():
    # 帶路徑時只看 basename
    assert _is_deletable_media("/a/b/ready/final.mp4") is True
    assert _is_deletable_media("/a/b/ready/cover.jpg") is False


# ── 純函式：規劃 ─────────────────────────────────────────────────────────────

class _Cfg:
    def __init__(self, days, enabled=True):
        self.days = days
        self.enabled = enabled


class _Job:
    def __init__(self, id, project_dir, uploaded_at, status="ready"):
        self.id = id
        self.project_dir = project_dir
        self.uploaded_at = uploaded_at
        self.status = status


def test_plan_deletions_expired_enabled():
    up = NOW - timedelta(days=40)
    jobs = [_Job("J-0001", "/p/J-0001", up)]
    configs = {"final": _Cfg(30, enabled=True)}
    plan = plan_deletions(jobs, configs, NOW)
    assert len(plan) == 1
    assert plan[0]["job_id"] == "J-0001"
    assert plan[0]["tier"] == "final"
    assert plan[0]["dirs"] == [os.path.join("/p/J-0001", "ready")]


def test_plan_deletions_disabled_tier_skipped():
    up = NOW - timedelta(days=40)
    jobs = [_Job("J-0001", "/p/J-0001", up)]
    configs = {"final": _Cfg(30, enabled=False)}
    assert plan_deletions(jobs, configs, NOW) == []


def test_plan_deletions_not_yet_expired_skipped():
    up = NOW - timedelta(days=10)
    jobs = [_Job("J-0001", "/p/J-0001", up)]
    configs = {"final": _Cfg(30, enabled=True)}
    assert plan_deletions(jobs, configs, NOW) == []


def test_plan_deletions_uploaded_none_skipped():
    # 防呆第二層：即使傳進未上傳的 job 也不規劃
    jobs = [_Job("J-0001", "/p/J-0001", None)]
    configs = {"rejected": _Cfg(2, enabled=True)}
    assert plan_deletions(jobs, configs, NOW) == []


def test_plan_deletions_rejected_maps_two_dirs():
    up = NOW - timedelta(days=5)
    jobs = [_Job("J-0001", "/p/J-0001", up)]
    configs = {"rejected": _Cfg(2, enabled=True)}
    plan = plan_deletions(jobs, configs, NOW)
    assert plan[0]["dirs"] == [
        os.path.join("/p/J-0001", "rejected"),
        os.path.join("/p/J-0001", "candidates"),
    ]


def test_plan_deletions_uploaded_status_still_swept():
    """終態 uploaded 任務（D-041）仍會被掃——保留只看 uploaded_at，不看 status。"""
    up = NOW - timedelta(days=40)
    jobs = [_Job("J-0001", "/p/J-0001", up, status="uploaded")]
    configs = {"final": _Cfg(30, enabled=True)}
    plan = plan_deletions(jobs, configs, NOW)
    assert len(plan) == 1
    assert plan[0]["job_id"] == "J-0001"
    assert plan[0]["tier"] == "final"


# ── tmp_path：實際檔案保護 ───────────────────────────────────────────────────

def _build_project(tmp_path):
    """建立完整專案夾與各類檔案，回傳 project_dir 字串。"""
    proj = tmp_path / "2026-06-01__bgm__J-0001"
    for sub in ("candidates", "selected", "cover", "ready", "rejected"):
        (proj / sub).mkdir(parents=True)
    # 媒體（該刪）
    (proj / "candidates" / "cand_01.png").write_bytes(b"x" * 1024)
    (proj / "candidates" / "cand_02.wav").write_bytes(b"x" * 1024)
    (proj / "selected" / "inter.mp4").write_bytes(b"x" * 2048)
    (proj / "rejected" / "loser.png").write_bytes(b"x" * 512)
    (proj / "ready" / "final.mp4").write_bytes(b"x" * 4096)
    # 永不刪（文案 / 封面 / 中繼）
    (proj / "ready" / "title.txt").write_text("title")
    (proj / "ready" / "tags.txt").write_text("tags")
    (proj / "ready" / "copy.json").write_text("{}")
    (proj / "ready" / "cover.jpg").write_bytes(b"x" * 256)   # ready/ 內封面副本
    (proj / "cover" / "cover.jpg").write_bytes(b"x" * 256)   # cover/ 主封面
    return str(proj)


def test_execute_deletions_deletes_media_keeps_protected(tmp_path):
    proj = _build_project(tmp_path)
    plan = [
        {"job_id": "J-0001", "tier": "rejected",
         "dirs": [os.path.join(proj, "rejected"), os.path.join(proj, "candidates")]},
        {"job_id": "J-0001", "tier": "selected",
         "dirs": [os.path.join(proj, "selected")]},
        {"job_id": "J-0001", "tier": "final",
         "dirs": [os.path.join(proj, "ready")]},
    ]
    report = execute_deletions(plan, dry_run=False)

    # 媒體已刪
    assert not os.path.exists(os.path.join(proj, "candidates", "cand_01.png"))
    assert not os.path.exists(os.path.join(proj, "candidates", "cand_02.wav"))
    assert not os.path.exists(os.path.join(proj, "selected", "inter.mp4"))
    assert not os.path.exists(os.path.join(proj, "rejected", "loser.png"))
    assert not os.path.exists(os.path.join(proj, "ready", "final.mp4"))
    # 文案 / 封面 / 中繼永遠保留
    assert os.path.exists(os.path.join(proj, "ready", "title.txt"))
    assert os.path.exists(os.path.join(proj, "ready", "tags.txt"))
    assert os.path.exists(os.path.join(proj, "ready", "copy.json"))
    assert os.path.exists(os.path.join(proj, "ready", "cover.jpg"))
    assert os.path.exists(os.path.join(proj, "cover", "cover.jpg"))
    # 報告
    assert sum(d["files"] for d in report["deletions"]) == 5
    assert report["errors"] == []


def test_execute_deletions_dry_run_keeps_everything(tmp_path):
    proj = _build_project(tmp_path)
    plan = [{"job_id": "J-0001", "tier": "final",
             "dirs": [os.path.join(proj, "ready")]}]
    report = execute_deletions(plan, dry_run=True)
    # dry-run：檔案都還在，但有計數
    assert os.path.exists(os.path.join(proj, "ready", "final.mp4"))
    assert report["deletions"][0]["files"] == 1
    assert report["deletions"][0]["dry_run"] is True


def test_execute_deletions_missing_dir_no_error(tmp_path):
    # 目錄不存在（離線庫）→ 不報錯、不刪
    plan = [{"job_id": "J-X", "tier": "final",
             "dirs": [str(tmp_path / "nope" / "ready")]}]
    report = execute_deletions(plan)
    assert report["deletions"] == []
    assert report["errors"] == []


# ── FakeDB：run_retention_sweep 串接 ─────────────────────────────────────────

class _FakeScalars:
    def __init__(self, items):
        self._items = items

    def all(self):
        return self._items


class _FakeResult:
    def __init__(self, items):
        self._items = items

    def scalars(self):
        return _FakeScalars(self._items)


class _FakeDB:
    """依序回傳預備好的結果集；記錄 execute 次數以確認沒有額外 SQL。"""
    def __init__(self, results):
        self._results = list(results)
        self._i = 0
        self.calls = 0

    async def execute(self, *_a, **_k):
        self.calls += 1
        out = self._results[self._i]
        self._i += 1
        return _FakeResult(out)


class _CfgRow:
    def __init__(self, tier, days, enabled):
        self.tier = tier
        self.days = days
        self.enabled = enabled


async def test_run_sweep_enabled_deletes_disabled_skips(tmp_path):
    proj = _build_project(tmp_path)
    up = NOW - timedelta(days=40)
    cfg_rows = [
        _CfgRow("final", 30, True),       # 到期+啟用 → 刪 ready 成片
        _CfgRow("selected", 30, False),   # 關閉 → 不刪 selected
        _CfgRow("rejected", 2, True),     # 到期+啟用 → 刪 rejected+candidates
    ]
    jobs = [_Job("J-0001", proj, up)]
    db = _FakeDB([cfg_rows, jobs])

    report = await run_retention_sweep(db, now=NOW)

    # final / rejected 媒體刪除
    assert not os.path.exists(os.path.join(proj, "ready", "final.mp4"))
    assert not os.path.exists(os.path.join(proj, "rejected", "loser.png"))
    assert not os.path.exists(os.path.join(proj, "candidates", "cand_01.png"))
    # selected 關閉 → 保留
    assert os.path.exists(os.path.join(proj, "selected", "inter.mp4"))
    # 逆境：封面 / 文案永遠保留（D-039）
    assert os.path.exists(os.path.join(proj, "ready", "title.txt"))
    assert os.path.exists(os.path.join(proj, "ready", "copy.json"))
    assert os.path.exists(os.path.join(proj, "ready", "cover.jpg"))
    assert os.path.exists(os.path.join(proj, "cover", "cover.jpg"))
    assert report["jobs_considered"] == 1
    # 只有兩次查詢（config + jobs）；本函式不發任何 DELETE SQL（DB row 永不硬刪）
    assert db.calls == 2


async def test_run_sweep_all_disabled_short_circuits(tmp_path):
    proj = _build_project(tmp_path)
    cfg_rows = [
        _CfgRow("final", 30, False),
        _CfgRow("selected", 30, False),
        _CfgRow("rejected", 2, False),
    ]
    db = _FakeDB([cfg_rows])   # 不會查到 jobs（短路）
    report = await run_retention_sweep(db, now=NOW)
    assert report["deletions"] == []
    assert report["jobs_considered"] == 0
    assert db.calls == 1   # 只查 config 就短路，沒查 jobs
    # 全程沒刪任何檔
    assert os.path.exists(os.path.join(proj, "ready", "final.mp4"))


async def test_run_sweep_default_now(tmp_path, monkeypatch):
    # now=None 時走 datetime.now(timezone.utc)；用一個遠古上傳時間確保到期
    proj = _build_project(tmp_path)
    up = datetime(2000, 1, 1, tzinfo=timezone.utc)
    cfg_rows = [_CfgRow("final", 30, True)]
    jobs = [_Job("J-0001", proj, up)]
    db = _FakeDB([cfg_rows, jobs])
    report = await run_retention_sweep(db)   # now 預設
    assert not os.path.exists(os.path.join(proj, "ready", "final.mp4"))
    assert report["jobs_considered"] == 1


# ── scheduler 串接：sweep job 註冊 ───────────────────────────────────────────

def test_apply_retention_sweep_registers_job():
    from unittest.mock import MagicMock
    from orchestrator.scheduler import SchedulerService

    sched = MagicMock()
    sched.get_job.return_value = None   # 尚無舊 job
    svc = SchedulerService()
    svc._apply_retention_sweep(sched)

    sched.add_job.assert_called_once()
    _args, kwargs = sched.add_job.call_args
    assert kwargs["id"] == "daily_retention_sweep"
    assert kwargs["replace_existing"] is True
    # 觸發器為 CronTrigger，時、分對齊常數
    trigger = kwargs["trigger"]
    assert trigger.__class__.__name__ == "CronTrigger"
    fields = {f.name: str(f) for f in trigger.fields}
    assert fields["hour"] == str(retention.RETENTION_SWEEP_HOUR)
    assert fields["minute"] == str(retention.RETENTION_SWEEP_MINUTE)


def test_apply_retention_sweep_replaces_existing():
    from unittest.mock import MagicMock
    from orchestrator.scheduler import SchedulerService

    sched = MagicMock()
    sched.get_job.return_value = object()   # 已有舊 job → 應先移除
    svc = SchedulerService()
    svc._apply_retention_sweep(sched)

    sched.remove_job.assert_called_once_with("daily_retention_sweep")
    sched.add_job.assert_called_once()
