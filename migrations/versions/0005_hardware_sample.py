"""hardware_sample table (S-026 Unit C：硬體低頻取樣，供 K 線歷史趨勢)

Revision ID: 0005
Revises: 0004
Create Date: 2026-06-19

每 HW_SAMPLE_INTERVAL_SECS 由排程器寫一列；GET /api/hardware 依粒度分桶彙整。
低頻取樣 + 保留窗裁剪（D-026/D-027），避免無限成長。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from alembic import op

revision: str = "0005"
down_revision: Union[str, None] = "0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "hardware_sample",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("ts", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("cpu_pct", sa.Float, nullable=False, server_default="0"),
        sa.Column("ram_pct", sa.Float, nullable=False, server_default="0"),
        sa.Column("gpus", postgresql.JSONB, nullable=False,
                  server_default=sa.text("'[]'::jsonb")),
    )
    op.create_index("ix_hardware_sample_ts", "hardware_sample", ["ts"])


def downgrade() -> None:
    op.drop_index("ix_hardware_sample_ts", table_name="hardware_sample")
    op.drop_table("hardware_sample")
