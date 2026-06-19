"""backfill ready+uploaded_at → uploaded

Revision ID: 0004
Revises: 0003
Create Date: 2026-06-19

把「已標上傳完成卻仍停在 ready」的歷史列轉成終態 uploaded。
拆成獨立 migration：PG 不允許在「加 enum 值」的同一交易內使用該新值。
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0004"
down_revision: Union[str, None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "UPDATE video_job SET status='uploaded' "
        "WHERE status='ready' AND uploaded_at IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("UPDATE video_job SET status='ready' WHERE status='uploaded'")
