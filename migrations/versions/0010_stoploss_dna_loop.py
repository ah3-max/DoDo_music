"""階段三：stoploss_loop_type 加 'dna' + 預設 dna 停損設定

Revision ID: 0010
Revises: 0008
Create Date: 2026-09-11

dna gate 原無對應停損迴圈 → auto reject 無上限退回（風險）。加 enum 值 'dna' 並
seed 一筆預設停損設定，讓 dna auto reject 也受次數/時間上限約束（D-014）。

PG 的 ALTER TYPE ADD VALUE 新值在同一交易不可被後續 SQL 使用（UnsafeNewEnumValueUsageError）；
故 ADD VALUE 包 autocommit_block 即時提交，之後 INSERT 用該值在新交易才安全
（見 CLAUDE.md Gotcha / 0003+0004）。

序號說明：A 軌第二支 migration，down_revision=0008（0009 保留給 B 軌，兩支以 0008 為共同上游）。
downgrade 為 no-op（PG 不支援移除 enum 值）。
"""
import uuid
from typing import Sequence, Union

from alembic import op

revision: str = "0010"
down_revision: Union[str, None] = "0008"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE stoploss_loop_type ADD VALUE IF NOT EXISTS 'dna'")
    # 新交易：安全使用新 enum 值
    op.execute(f"""
        INSERT INTO stoploss_config (id, loop_type, max_iterations, max_minutes)
        VALUES ('{uuid.uuid4()}', 'dna', 3, 20)
        ON CONFLICT (loop_type) DO NOTHING
    """)


def downgrade() -> None:
    op.execute("DELETE FROM stoploss_config WHERE loop_type = 'dna'")
    # PostgreSQL 不支援移除 enum 值；no-op
