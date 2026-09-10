"""P1/S-022：qc_result.loop_score + asset.meta

Revision ID: 0008
Revises: 0007
Create Date: 2026-09-10

A 軌（BGM 產線）保留序號（接手說明 §4.2）。B 軌以 0008 為上游（0009）。

- qc_result.loop_score FLOAT NULL：可循環性 0~1（D6，P3 選錨點/P4 編排用）。
- asset.meta JSONB NOT NULL DEFAULT '{}'：產物中繼資料（P2 存 prompt/seed/score、
  P3 存家族角色 role/parent）。一次加齊，避免第二支 migration（§4.3 鍵名凍結）。

純加欄、無 enum 變更 → 不需 autocommit_block。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from alembic import op

revision: str = "0008"
down_revision: Union[str, None] = "0007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("qc_result", sa.Column("loop_score", sa.Float, nullable=True))
    op.add_column(
        "asset",
        sa.Column(
            "meta",
            postgresql.JSONB,
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )


def downgrade() -> None:
    op.drop_column("asset", "meta")
    op.drop_column("qc_result", "loop_score")
