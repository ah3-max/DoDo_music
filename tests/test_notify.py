"""
S-028 通知（FR-014）測試。

涵蓋：
- notify_event 各事件的 n8n payload 與 Telegram 文案（mock httpx）
- 失敗一律 swallow、未設定即 no-op（不阻斷主流程）
- 呼叫點：_handle_auto_reject 達停損上限 → 發 stoploss_hit
- 通知中心：categorize 狀態衍生分類 + GET /api/notifications 彙整
（advance_job error 分支發 error 事件的接線見 test_statemachine_gate.py，沿用該檔 _advance_env 夾具）
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# 夾具：假 httpx.AsyncClient（記錄每次 post 的 url / json）
# ---------------------------------------------------------------------------

def _fake_httpx():
    calls = []

    class _FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None, **k):
            calls.append({"url": url, "json": json})
            return SimpleNamespace(status_code=200)

    return _FakeClient, calls


def _job(**kw):
    kw.setdefault("title", "晨間爵士")
    kw.setdefault("project_dir", "/x")
    return SimpleNamespace(**kw)


def _only_n8n(monkeypatch):
    from orchestrator import notify
    monkeypatch.setattr(notify.settings, "n8n_webhook_url", "http://n8n/hook")
    monkeypatch.setattr(notify.settings, "telegram_bot_token", "")


def _only_telegram(monkeypatch):
    from orchestrator import notify
    monkeypatch.setattr(notify.settings, "n8n_webhook_url", "")
    monkeypatch.setattr(notify.settings, "telegram_bot_token", "TBOT")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "123")


# ---------------------------------------------------------------------------
# n8n payload
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_n8n_stoploss_hit_payload(monkeypatch):
    from orchestrator import notify
    _only_n8n(monkeypatch)
    FakeClient, calls = _fake_httpx()
    monkeypatch.setattr(notify.httpx, "AsyncClient", FakeClient)

    await notify.notify_event("stoploss_hit", _job(id="J-0001"), loop="qc", gate="music")

    assert len(calls) == 1
    body = calls[0]["json"]
    assert body["event"] == "stoploss_hit"
    assert body["job_id"] == "J-0001"
    assert body["loop"] == "qc"
    assert body["gate"] == "music"


@pytest.mark.asyncio
async def test_n8n_error_payload(monkeypatch):
    from orchestrator import notify
    _only_n8n(monkeypatch)
    FakeClient, calls = _fake_httpx()
    monkeypatch.setattr(notify.httpx, "AsyncClient", FakeClient)

    await notify.notify_event("error", _job(id="J-0007"), stage=3, reason="boom")

    body = calls[0]["json"]
    assert body["event"] == "error"
    assert body["job_id"] == "J-0007"
    assert body["stage"] == 3
    assert body["reason"] == "boom"


# ---------------------------------------------------------------------------
# Telegram 文案模板
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_telegram_error_template_renders_fields(monkeypatch):
    from orchestrator import notify
    _only_telegram(monkeypatch)
    FakeClient, calls = _fake_httpx()
    monkeypatch.setattr(notify.httpx, "AsyncClient", FakeClient)

    await notify.notify_event("error", _job(id="J-9", title="x"), stage=3, reason="boom")

    assert len(calls) == 1
    assert "api.telegram.org" in calls[0]["url"]
    text = calls[0]["json"]["text"]
    assert calls[0]["json"]["chat_id"] == "123"
    assert "J-9" in text and "3" in text and "boom" in text


@pytest.mark.asyncio
async def test_telegram_stoploss_template_renders_loop(monkeypatch):
    from orchestrator import notify
    _only_telegram(monkeypatch)
    FakeClient, calls = _fake_httpx()
    monkeypatch.setattr(notify.httpx, "AsyncClient", FakeClient)

    await notify.notify_event("stoploss_hit", _job(id="J-5", title="夜雨"), loop="selection", gate="img")

    text = calls[0]["json"]["text"]
    assert "J-5" in text and "selection" in text and "夜雨" in text


@pytest.mark.asyncio
async def test_telegram_unknown_event_falls_back(monkeypatch):
    """未知事件用 fallback 文案，不拋例外。"""
    from orchestrator import notify
    _only_telegram(monkeypatch)
    FakeClient, calls = _fake_httpx()
    monkeypatch.setattr(notify.httpx, "AsyncClient", FakeClient)

    await notify.notify_event("whatever", _job(id="J-1"))
    assert "J-1" in calls[0]["json"]["text"]


# ---------------------------------------------------------------------------
# 失敗不阻斷 / 未設定 no-op
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_notify_swallows_httpx_failure(monkeypatch):
    from orchestrator import notify
    _only_n8n(monkeypatch)

    class _BoomClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, *a, **k):
            raise RuntimeError("network down")

    monkeypatch.setattr(notify.httpx, "AsyncClient", _BoomClient)
    # 不應拋例外
    await notify.notify_event("error", _job(id="J-1"), stage=1, reason="x")


@pytest.mark.asyncio
async def test_notify_noop_when_unconfigured(monkeypatch):
    from orchestrator import notify
    monkeypatch.setattr(notify.settings, "n8n_webhook_url", "")
    monkeypatch.setattr(notify.settings, "telegram_bot_token", "")
    FakeClient, calls = _fake_httpx()
    monkeypatch.setattr(notify.httpx, "AsyncClient", FakeClient)

    await notify.notify_event("error", _job(id="J-1"), stage=1, reason="x")
    assert calls == []   # 兩個管道都未設定 → 完全不發


# ---------------------------------------------------------------------------
# 呼叫點：停損達上限 → stoploss_hit（_handle_auto_reject）
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_handle_auto_reject_at_limit_emits_stoploss_hit():
    from orchestrator import statemachine as sm
    job = MagicMock(id="J-1", gate_state={}, status="render", stage=4)
    mgr = MagicMock()
    mgr.tick = MagicMock()
    mgr.check = AsyncMock(return_value=False)   # 達上限
    db = AsyncMock()
    notify = AsyncMock()
    with patch("orchestrator.stoploss.get_stoploss_manager", lambda: mgr), \
         patch("orchestrator.notify.notify_event", notify):
        await sm._handle_auto_reject(job, "music", 4, db)

    notify.assert_awaited_once()
    args, kwargs = notify.await_args
    assert args[0] == "stoploss_hit"
    assert args[1] is job
    assert kwargs["gate"] == "music"
    assert kwargs["loop"] == "qc"   # GATE_LOOP["music"]


@pytest.mark.asyncio
async def test_handle_auto_reject_within_limit_no_event():
    """未達上限（退回重做）不發 stoploss_hit。"""
    from orchestrator import statemachine as sm
    job = MagicMock(id="J-1", gate_state={}, status="render", stage=3)
    mgr = MagicMock()
    mgr.tick = MagicMock()
    mgr.check = AsyncMock(return_value=True)    # 未達上限
    db = AsyncMock()
    notify = AsyncMock()
    with patch("orchestrator.stoploss.get_stoploss_manager", lambda: mgr), \
         patch("orchestrator.notify.notify_event", notify):
        await sm._handle_auto_reject(job, "img", 2, db)

    notify.assert_not_awaited()


# ---------------------------------------------------------------------------
# 通知中心：categorize 狀態衍生分類
# ---------------------------------------------------------------------------

def _nj(status, reason=None):
    return SimpleNamespace(status=status, error_reason=reason)


def test_categorize_awaiting():
    from orchestrator.api.notifications import categorize
    assert categorize(_nj("awaiting")) == "awaiting"


def test_categorize_ready():
    from orchestrator.api.notifications import categorize
    assert categorize(_nj("ready")) == "ready"


def test_categorize_stoploss_vs_plain_error():
    from orchestrator.api.notifications import categorize
    assert categorize(_nj("error", "stoploss: qc 達上限，需人工介入")) == "stoploss"
    assert categorize(_nj("error", "stage 2 handler returned False")) == "error"
    assert categorize(_nj("error", None)) == "error"


def test_categorize_non_notify_status_is_none():
    from orchestrator.api.notifications import categorize
    assert categorize(_nj("queue")) is None
    assert categorize(_nj("render")) is None
    assert categorize(_nj("archived")) is None


def test_categorize_uploaded_is_none():
    # uploaded 為終態（D-041），刻意不入通知中心 → categorize 須回 None
    from orchestrator.api.notifications import categorize
    assert categorize(_nj("uploaded")) is None


def test_uploaded_excluded_from_notify_statuses():
    # 查詢層即排除已上傳：uploaded 不在 NOTIFY_STATUSES → 根本不撈
    from orchestrator.api.notifications import NOTIFY_STATUSES
    assert "uploaded" not in NOTIFY_STATUSES


# ---------------------------------------------------------------------------
# 通知中心：GET /api/notifications 彙整
# ---------------------------------------------------------------------------

def _vj(id_, status, reason=None, stage=0):
    return SimpleNamespace(
        id=id_, title="t", stage=stage, status=status,
        error_reason=reason, updated_at=None,
    )


@pytest.mark.asyncio
async def test_list_notifications_buckets_and_summary():
    from orchestrator.api.notifications import list_notifications
    rows = [
        _vj("J-1", "awaiting"),
        _vj("J-2", "ready"),
        _vj("J-3", "error", "stoploss: qc 達上限"),
        _vj("J-4", "error", "boom"),
    ]
    res = MagicMock()
    res.scalars.return_value.all.return_value = rows
    db = AsyncMock()
    db.execute = AsyncMock(return_value=res)

    out = await list_notifications(db)
    s = out["data"]["summary"]
    assert s == {"awaiting": 1, "ready": 1, "stoploss": 1, "error": 1, "total": 4}
    items = out["data"]["items"]
    assert items["stoploss"][0]["id"] == "J-3"
    assert items["error"][0]["id"] == "J-4"
    assert items["awaiting"][0]["stage_name"] == "選材"


@pytest.mark.asyncio
async def test_list_notifications_excludes_uploaded():
    """即使查詢層漏放 uploaded（防 categorize 漏網），也不入任何桶、不計 total（D-041）。"""
    from orchestrator.api.notifications import list_notifications
    rows = [
        _vj("J-1", "ready"),
        _vj("J-9", "uploaded"),   # 已標上傳完成 → 不應出現在任何桶
    ]
    res = MagicMock()
    res.scalars.return_value.all.return_value = rows
    db = AsyncMock()
    db.execute = AsyncMock(return_value=res)

    out = await list_notifications(db)
    assert out["data"]["summary"] == {
        "awaiting": 0, "ready": 1, "stoploss": 0, "error": 0, "total": 1,
    }
    all_ids = [it["id"] for bucket in out["data"]["items"].values() for it in bucket]
    assert "J-9" not in all_ids
