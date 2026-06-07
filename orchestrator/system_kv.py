"""system_kv 通用 KV 設定的單一存取點（取代各處 raw SQL）。"""
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.models.db import SystemKv

# Gate 三模式預設（唯一定義處；D-021）
DEFAULT_GATES = {"dna": "off", "img": "off", "music": "off", "upload": "manual"}


async def get_json(db: AsyncSession, key: str, default: Any = None) -> Any:
    row = (await db.execute(select(SystemKv).where(SystemKv.key == key))).scalar_one_or_none()
    if row is None:
        return default
    try:
        return json.loads(row.value)
    except (json.JSONDecodeError, TypeError):
        return default


async def set_json(db: AsyncSession, key: str, value: Any) -> None:
    row = (await db.execute(select(SystemKv).where(SystemKv.key == key))).scalar_one_or_none()
    if row is None:
        db.add(SystemKv(key=key, value=json.dumps(value)))
    else:
        row.value = json.dumps(value)
    await db.commit()
