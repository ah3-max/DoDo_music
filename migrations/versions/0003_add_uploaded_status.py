"""add uploaded to job_status enum

Revision ID: 0003
Revises: 0002
Create Date: 2026-06-19

PG 的 ALTER TYPE ... ADD VALUE 加的新值，在「同一交易」內不可被後續 SQL 使用
（asyncpg: UnsafeNewEnumValueUsageError）。而 alembic 預設把整個 `upgrade head`
（含 0004 的 UPDATE）包在單一交易裡 —— 故僅把回填拆到 0004 仍不夠，0003、0004 會同交易。
解法：用 alembic 的 autocommit_block 讓本 ADD VALUE 在自有交易即時提交，
之後 0004 在新交易即可安全使用該值。downgrade 為 no-op（PG 不支援移除 enum 值）。
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0003"
down_revision: Union[str, None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # autocommit_block：暫時跳出 alembic 的外層交易、以 autocommit 執行，
    # 使新 enum 值在 0004 使用前已提交（解 UnsafeNewEnumValueUsageError）。
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE job_status ADD VALUE IF NOT EXISTS 'uploaded'")


def downgrade() -> None:
    # PostgreSQL 不支援移除 enum 值；no-op（與 0002 一致）
    pass
