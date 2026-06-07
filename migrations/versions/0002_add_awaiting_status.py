"""add awaiting to job_status enum

Revision ID: 0002
Revises: 0001
Create Date: 2026-06-06

注意：PG 的 ALTER TYPE ... ADD VALUE 在同一交易內無法立刻使用新值（PG 12+ 單純 ADD 可行）。
downgrade 為 no-op：PostgreSQL 不支援移除 enum 值。
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0002"
down_revision: Union[str, None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TYPE job_status ADD VALUE IF NOT EXISTS 'awaiting'")


def downgrade() -> None:
    # PostgreSQL 不支援移除 enum 值；此 downgrade 為 no-op
    pass
