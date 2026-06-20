"""add comfy_node table (生成工作站／節點：Part 2 節點管理 + Part 3 硬體監控共用)

Revision ID: 0007
Revises: 0006
Create Date: 2026-06-20

D-A：節點成為一等公民。ComfyUI 位址原僅存於 routing_rule.endpoint（純文字）與
COMFY_ENDPOINTS env；本表把節點獨立出來，供節點 CRUD/模型下拉/測試反應秒數，並
作為硬體監控對象（Part 3）。kind 用純文字（'comfyui'|'studio'|...）保留彈性，
不建 enum（無 0003/0004 的 autocommit_block 顧慮）。endpoint unique；soft 停用
走 is_active（NG-008）。routing_rule.endpoint 不動（向後相容既有 seed）。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from alembic import op

revision: str = "0007"
down_revision: Union[str, None] = "0006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "comfy_node",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("endpoint", sa.Text, nullable=False, unique=True),
        sa.Column("kind", sa.String(20), nullable=False, server_default="comfyui"),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_latency_ms", sa.Float, nullable=True),
        sa.Column("note", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_comfy_node_is_active", "comfy_node", ["is_active"])


def downgrade() -> None:
    op.drop_index("ix_comfy_node_is_active", table_name="comfy_node")
    op.drop_table("comfy_node")
