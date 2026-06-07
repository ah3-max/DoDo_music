"""
G4 system_kv helper round-trip 測試。
get_json / set_json / DEFAULT_GATES 的基本語意，不依賴真實 DB。
"""
import pytest
from unittest.mock import AsyncMock, MagicMock

from orchestrator.system_kv import DEFAULT_GATES, get_json, set_json


def _make_db(existing_value=None):
    """回傳 mock AsyncSession；existing_value=None 表示 key 不存在。"""
    db = AsyncMock()
    if existing_value is None:
        row = None
    else:
        row = MagicMock()
        row.value = existing_value
    result = MagicMock()
    result.scalar_one_or_none.return_value = row
    db.execute = AsyncMock(return_value=result)
    return db


@pytest.mark.asyncio
async def test_get_json_key_not_found_returns_default():
    db = _make_db(existing_value=None)
    result = await get_json(db, "missing_key", default={"x": 1})
    assert result == {"x": 1}


@pytest.mark.asyncio
async def test_get_json_existing_key_parses_correctly():
    db = _make_db(existing_value='{"a": 42}')
    result = await get_json(db, "some_key")
    assert result == {"a": 42}


@pytest.mark.asyncio
async def test_get_json_bad_json_returns_default():
    db = _make_db(existing_value="not-valid-json{{{")
    result = await get_json(db, "bad_key", default="fallback")
    assert result == "fallback"


@pytest.mark.asyncio
async def test_set_json_inserts_new_row():
    db = _make_db(existing_value=None)
    await set_json(db, "gates", {"dna": "off"})
    db.add.assert_called_once()
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_set_json_updates_existing_row():
    db = _make_db(existing_value='{"dna":"off"}')
    # 取得 row mock 以驗證 value 被更新
    row = db.execute.return_value.scalar_one_or_none.return_value
    await set_json(db, "gates", {"dna": "manual"})
    import json
    assert json.loads(row.value) == {"dna": "manual"}
    db.commit.assert_awaited_once()


def test_default_gates_has_all_keys():
    assert set(DEFAULT_GATES.keys()) == {"dna", "img", "music", "upload"}
    assert DEFAULT_GATES["upload"] == "manual"
