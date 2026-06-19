"""add bench_run + bench_result tables (比測台 / 統一實驗平台)

Revision ID: 0006
Revises: 0005
Create Date: 2026-06-19

S-035 / FR-100：比測台後端引擎地基。新增 bench_run / bench_result 兩表 +
四個 bench_* enum（皆全新 CREATE TYPE，非 ALTER ADD VALUE，故無 0003/0004 的
autocommit_block 顧慮）。比測為產線旁路工具的永久紀錄；產物落 storage/_bench/
（不在此表、不進 projects/、retention 不清）。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from alembic import op

revision: str = "0006"
down_revision: Union[str, None] = "0005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ── ENUM types ────────────────────────────────────────────────────────
    op.execute("CREATE TYPE bench_task_type AS ENUM ('intel','image','video','music')")
    op.execute("CREATE TYPE bench_input_source AS ENUM ('manual','project','trending')")
    op.execute("CREATE TYPE bench_run_status AS ENUM ('active','archived')")
    op.execute("CREATE TYPE bench_result_status AS ENUM ('queued','running','done','failed')")

    # ── bench_run ─────────────────────────────────────────────────────────
    op.create_table(
        "bench_run",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("task_type", postgresql.ENUM(
            "intel", "image", "video", "music",
            name="bench_task_type", create_type=False), nullable=False),
        sa.Column("input_source", postgresql.ENUM(
            "manual", "project", "trending",
            name="bench_input_source", create_type=False),
            nullable=False, server_default="manual"),
        sa.Column("input_ref", sa.Text, nullable=True),
        sa.Column("conditions", postgresql.JSONB, nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("winner_ref", sa.Text, nullable=True),
        sa.Column("note", sa.Text, nullable=True),
        sa.Column("status", postgresql.ENUM(
            "active", "archived",
            name="bench_run_status", create_type=False),
            nullable=False, server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_bench_run_task_type", "bench_run", ["task_type"])
    op.create_index("ix_bench_run_status", "bench_run", ["status"])

    # ── bench_result ──────────────────────────────────────────────────────
    op.create_table(
        "bench_result",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("run_id", postgresql.UUID(as_uuid=False),
                  sa.ForeignKey("bench_run.id"), nullable=False),
        sa.Column("model_ref", sa.Text, nullable=False),
        sa.Column("gen_index", sa.Integer, nullable=False, server_default="0"),
        sa.Column("output_paths", postgresql.JSONB, nullable=False,
                  server_default=sa.text("'[]'::jsonb")),
        sa.Column("metrics", postgresql.JSONB, nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("elapsed_secs", sa.Float, nullable=True),
        sa.Column("status", postgresql.ENUM(
            "queued", "running", "done", "failed",
            name="bench_result_status", create_type=False),
            nullable=False, server_default="queued"),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_bench_result_run_id", "bench_result", ["run_id"])


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS bench_result CASCADE")
    op.execute("DROP TABLE IF EXISTS bench_run CASCADE")
    op.execute("DROP TYPE IF EXISTS bench_result_status")
    op.execute("DROP TYPE IF EXISTS bench_run_status")
    op.execute("DROP TYPE IF EXISTS bench_input_source")
    op.execute("DROP TYPE IF EXISTS bench_task_type")
