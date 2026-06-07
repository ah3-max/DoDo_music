"""initial schema

Revision ID: 0001
Revises:
Create Date: 2026-06-06
"""
from typing import Sequence, Union
from datetime import time

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from alembic import op

revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ── ENUM types ────────────────────────────────────────────────────────
    op.execute("CREATE TYPE job_status AS ENUM ('render','ready','paused','sched','queue','error','archived')")
    op.execute("CREATE TYPE asset_type AS ENUM ('image','video','music','cover','copy')")
    op.execute("CREATE TYPE asset_status AS ENUM ('candidate','selected','archived')")
    op.execute("CREATE TYPE workflow_task_type AS ENUM ('image','video','music')")
    op.execute("CREATE TYPE stoploss_loop_type AS ENUM ('selection','nurturing','qc')")
    op.execute("CREATE TYPE library_status AS ENUM ('active','offline','full')")
    op.execute("CREATE TYPE retention_tier AS ENUM ('rejected','selected','final')")
    op.execute("CREATE TYPE retention_trigger AS ENUM ('upload','complete')")

    # ── job_id sequence ────────────────────────────────────────────────────
    op.execute("CREATE SEQUENCE IF NOT EXISTS video_job_seq START 1")

    # ── storage_library ────────────────────────────────────────────────────
    op.create_table(
        "storage_library",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("label", sa.String(50), nullable=False),
        sa.Column("root_path", sa.Text, nullable=False, unique=True),
        sa.Column("priority", sa.Integer, nullable=False, server_default="0"),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("near_full_pct", sa.Integer, nullable=False, server_default="90"),
        sa.Column("status", postgresql.ENUM("active", "offline", "full",
                  name="library_status", create_type=False), nullable=False, server_default="active"),
        sa.Column("marker_version", sa.Integer, nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_storage_library_priority", "storage_library", ["priority"])
    op.create_index("ix_storage_library_status", "storage_library", ["status"])

    # ── qc_result ──────────────────────────────────────────────────────────
    op.create_table(
        "qc_result",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("key", sa.String(10), nullable=True),
        sa.Column("bpm", sa.Float, nullable=True),
        sa.Column("lufs", sa.Float, nullable=True),
        sa.Column("clipping", sa.Boolean, nullable=True),
        sa.Column("silence", sa.Boolean, nullable=True),
        sa.Column("deviation_from_anchor", sa.Float, nullable=True),
        sa.Column("passed", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )

    # ── dna_script ─────────────────────────────────────────────────────────
    op.create_table(
        "dna_script",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("job_id", sa.String(16), nullable=False, unique=True),
        sa.Column("key", sa.String(10), nullable=True),
        sa.Column("bpm", sa.Integer, nullable=True),
        sa.Column("instruments", postgresql.JSONB, nullable=True),
        sa.Column("mood", sa.String(100), nullable=True),
        sa.Column("references", postgresql.JSONB, nullable=True),
        sa.Column("visual_style", postgresql.JSONB, nullable=True),
        sa.Column("captions", postgresql.JSONB, nullable=True),
        sa.Column("copy_framework", sa.Text, nullable=True),
        sa.Column("atmosphere_to_dynamics", postgresql.JSONB, nullable=True),
        sa.Column("source_analysis", postgresql.JSONB, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )

    # ── video_job ──────────────────────────────────────────────────────────
    op.create_table(
        "video_job",
        sa.Column("id", sa.String(16), primary_key=True),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("length_target_min", sa.Integer, nullable=False, server_default="60"),
        sa.Column("stage", sa.SmallInteger, nullable=False, server_default="0"),
        sa.Column("status", postgresql.ENUM(
            "render", "ready", "paused", "sched", "queue", "error", "archived",
            name="job_status", create_type=False), nullable=False, server_default="queue"),
        sa.Column("priority", sa.Integer, nullable=False, server_default="0"),
        sa.Column("dna_script_id", postgresql.UUID(as_uuid=False),
                  sa.ForeignKey("dna_script.id"), nullable=True),
        sa.Column("library_id", postgresql.UUID(as_uuid=False),
                  sa.ForeignKey("storage_library.id"), nullable=False),
        sa.Column("project_dir", sa.Text, nullable=False),
        sa.Column("gate_state", postgresql.JSONB, nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_reason", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_video_job_status", "video_job", ["status"])
    op.create_index("ix_video_job_stage", "video_job", ["stage"])
    op.create_index("ix_video_job_priority", "video_job", ["priority"])
    op.create_index("ix_video_job_library_id", "video_job", ["library_id"])
    op.create_index("ix_video_job_uploaded_at", "video_job", ["uploaded_at"])
    op.create_index("ix_video_job_created_at", "video_job", ["created_at"])

    # FK: dna_script.job_id → video_job.id  (延後加，避免循環建表順序問題)
    op.create_foreign_key("fk_dna_job", "dna_script", "video_job", ["job_id"], ["id"])

    # ── asset ──────────────────────────────────────────────────────────────
    op.create_table(
        "asset",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("job_id", sa.String(16), sa.ForeignKey("video_job.id"), nullable=False),
        sa.Column("type", postgresql.ENUM(
            "image", "video", "music", "cover", "copy",
            name="asset_type", create_type=False), nullable=False),
        sa.Column("variant_index", sa.Integer, nullable=False, server_default="0"),
        sa.Column("path", sa.Text, nullable=False),
        sa.Column("is_winner", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("is_rejected", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("qc_result_id", postgresql.UUID(as_uuid=False),
                  sa.ForeignKey("qc_result.id"), nullable=True),
        sa.Column("status", postgresql.ENUM(
            "candidate", "selected", "archived",
            name="asset_status", create_type=False), nullable=False, server_default="candidate"),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_asset_job_id", "asset", ["job_id"])
    op.create_index("ix_asset_type", "asset", ["type"])

    # ── provider ───────────────────────────────────────────────────────────
    op.create_table(
        "provider",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("name", sa.String(50), nullable=False, unique=True),
        sa.Column("endpoint", sa.Text, nullable=False),
        sa.Column("api_key", sa.Text, nullable=True),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("models", postgresql.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )

    # ── model_role ─────────────────────────────────────────────────────────
    op.create_table(
        "model_role",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("role", sa.String(50), nullable=False, unique=True),
        sa.Column("provider_id", postgresql.UUID(as_uuid=False),
                  sa.ForeignKey("provider.id"), nullable=False),
        sa.Column("model", sa.String(100), nullable=False),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )

    # ── comfy_workflow ─────────────────────────────────────────────────────
    op.create_table(
        "comfy_workflow",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("task_type", postgresql.ENUM(
            "image", "video", "music",
            name="workflow_task_type", create_type=False), nullable=False),
        sa.Column("workflow_json", postgresql.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("model_length_secs", sa.Integer, nullable=False, server_default="0"),
        sa.Column("description", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )

    # ── routing_rule ───────────────────────────────────────────────────────
    op.create_table(
        "routing_rule",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("task_type", sa.String(50), nullable=False),
        sa.Column("genre", sa.String(50), nullable=True),
        sa.Column("workflow_id", postgresql.UUID(as_uuid=False),
                  sa.ForeignKey("comfy_workflow.id"), nullable=False),
        sa.Column("endpoint", sa.Text, nullable=False),
        sa.Column("priority", sa.Integer, nullable=False, server_default="0"),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_routing_rule_task_type", "routing_rule", ["task_type"])

    # ── time_window ────────────────────────────────────────────────────────
    op.create_table(
        "time_window",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("name", sa.String(20), nullable=False, unique=True),
        sa.Column("start_time", sa.Time, nullable=False),
        sa.Column("end_time", sa.Time, nullable=False),
        sa.Column("allowed_levels", postgresql.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )

    # ── stoploss_config ────────────────────────────────────────────────────
    op.create_table(
        "stoploss_config",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("loop_type", postgresql.ENUM(
            "selection", "nurturing", "qc",
            name="stoploss_loop_type", create_type=False), nullable=False, unique=True),
        sa.Column("max_iterations", sa.Integer, nullable=False, server_default="5"),
        sa.Column("max_minutes", sa.Integer, nullable=False, server_default="30"),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )

    # ── schedule_config ────────────────────────────────────────────────────
    op.create_table(
        "schedule_config",
        sa.Column("id", sa.String(16), primary_key=True),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("daily_time", sa.Time, nullable=False),
        sa.Column("max_queue_depth", sa.Integer, nullable=False, server_default="5"),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )

    # ── retention_config ───────────────────────────────────────────────────
    op.create_table(
        "retention_config",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("tier", postgresql.ENUM(
            "rejected", "selected", "final",
            name="retention_tier", create_type=False), nullable=False, unique=True),
        sa.Column("days", sa.Integer, nullable=False),
        sa.Column("trigger", postgresql.ENUM(
            "upload", "complete",
            name="retention_trigger", create_type=False), nullable=False),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.text("true")),
    )

    # ── system_kv  (通用 key-value 設定儲存，用於 gates 等小型設定) ────────────
    op.create_table(
        "system_kv",
        sa.Column("key", sa.String(50), primary_key=True),
        sa.Column("value", sa.Text, nullable=False),
    )

    # ── seed data ──────────────────────────────────────────────────────────
    _seed(op)


def _seed(op) -> None:
    import uuid
    from datetime import time as t

    lmstudio_id = str(uuid.uuid4())

    # 預設供應商：LM Studio
    op.execute(f"""
        INSERT INTO provider (id, name, endpoint, api_key, is_active, models)
        VALUES ('{lmstudio_id}', 'LM Studio (local)',
                'http://192.168.1.216:1234', NULL, true,
                '["default"]')
    """)

    # 預設角色對應
    roles = ["趨勢分析師", "製作人", "評審", "提示詞工程師", "文案"]
    for role in roles:
        op.execute(f"""
            INSERT INTO model_role (id, role, provider_id, model, is_active)
            VALUES ('{uuid.uuid4()}', '{role}', '{lmstudio_id}', 'default', true)
        """)

    # 預設時段窗（尖峰/中間/離峰）
    windows = [
        ("尖峰", "09:00", "22:00", '["cpu_light","gpu_interactive"]'),
        ("中間", "22:00", "00:00", '["cpu_light","gpu_interactive","gpu_heavy"]'),
        ("離峰", "00:00", "09:00", '["cpu_light","gpu_interactive","gpu_heavy"]'),
    ]
    for name, start, end, levels in windows:
        op.execute(f"""
            INSERT INTO time_window (id, name, start_time, end_time, allowed_levels)
            VALUES ('{uuid.uuid4()}', '{name}', '{start}', '{end}', '{levels}')
        """)

    # 預設停損：三迴圈
    for loop_type, max_iter, max_min in [
        ("selection", 3, 30),
        ("nurturing", 5, 60),
        ("qc", 5, 30),
    ]:
        op.execute(f"""
            INSERT INTO stoploss_config (id, loop_type, max_iterations, max_minutes)
            VALUES ('{uuid.uuid4()}', '{loop_type}', {max_iter}, {max_min})
        """)

    # 預設排程設定
    op.execute("""
        INSERT INTO schedule_config (id, enabled, daily_time, max_queue_depth)
        VALUES ('default', true, '02:00', 5)
    """)

    # 預設保留策略（D-034）
    for tier, days, trigger in [
        ("rejected", 2, "upload"),
        ("selected", 30, "complete"),
        ("final", 30, "upload"),
    ]:
        op.execute(f"""
            INSERT INTO retention_config (id, tier, days, trigger, enabled)
            VALUES ('{uuid.uuid4()}', '{tier}', {days}, '{trigger}', true)
        """)


def downgrade() -> None:
    for table in [
        "retention_config", "schedule_config", "stoploss_config",
        "time_window", "routing_rule", "comfy_workflow",
        "model_role", "provider", "asset", "video_job",
        "dna_script", "qc_result", "storage_library", "system_kv",
    ]:
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")

    for enum in [
        "job_status", "asset_type", "asset_status", "workflow_task_type",
        "stoploss_loop_type", "library_status", "retention_tier", "retention_trigger",
    ]:
        op.execute(f"DROP TYPE IF EXISTS {enum}")

    op.execute("DROP SEQUENCE IF EXISTS video_job_seq")
