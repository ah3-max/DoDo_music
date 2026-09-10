import uuid
from datetime import datetime, time
from typing import Optional
from sqlalchemy import (
    BigInteger, Boolean, Column, DateTime, Enum, Float, ForeignKey,
    Index, Integer, SmallInteger, String, Text, Time, func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, relationship


class Base(DeclarativeBase):
    pass


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def _uuid():
    return str(uuid.uuid4())


# ---------------------------------------------------------------------------
# video_job
# ---------------------------------------------------------------------------

class VideoJob(Base):
    __tablename__ = "video_job"

    id = Column(String(16), primary_key=True)           # 'J-####'
    title = Column(String(120), nullable=False)
    length_target_min = Column(Integer, nullable=False, default=60)
    stage = Column(SmallInteger, nullable=False, default=0)
    status = Column(
        Enum("render", "ready", "paused", "sched", "queue", "error", "archived", "awaiting", "uploaded",
             name="job_status"),
        nullable=False, default="queue",
    )
    # 數字越小越優先（FIFO；調小可插隊）；loop 與 list 皆 asc（F4）
    priority = Column(Integer, nullable=False, default=0)
    dna_script_id = Column(UUID(as_uuid=False), ForeignKey("dna_script.id"), nullable=True)
    library_id = Column(UUID(as_uuid=False), ForeignKey("storage_library.id"), nullable=False)
    project_dir = Column(Text, nullable=False)
    gate_state = Column(JSONB, nullable=False, default=dict)
    uploaded_at = Column(DateTime(timezone=True), nullable=True)
    error_reason = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False,
                        server_default=func.now(), onupdate=func.now())

    # VideoJob↔DnaScript 雙向 FK：兩側皆明確指定用 DnaScript.job_id 作 join 條件
    # dna_script_id 欄保留備用，但關聯不用它（避免 SQLAlchemy 方向歧義）
    dna_script = relationship(
        "DnaScript",
        primaryjoin="VideoJob.id == DnaScript.job_id",
        foreign_keys="[DnaScript.job_id]",
        back_populates="job",
        uselist=False,
    )
    assets = relationship("Asset", back_populates="job")
    library = relationship("StorageLibrary", back_populates="jobs")

    __table_args__ = (
        Index("ix_video_job_status", "status"),
        Index("ix_video_job_stage", "stage"),
        Index("ix_video_job_priority", "priority"),
        Index("ix_video_job_library_id", "library_id"),
        Index("ix_video_job_uploaded_at", "uploaded_at"),
        Index("ix_video_job_created_at", "created_at"),
    )


# ---------------------------------------------------------------------------
# dna_script
# ---------------------------------------------------------------------------

class DnaScript(Base):
    __tablename__ = "dna_script"

    id = Column(UUID(as_uuid=False), primary_key=True, default=_uuid)
    job_id = Column(String(16), ForeignKey("video_job.id"), nullable=False, unique=True)
    key = Column(String(10), nullable=True)
    bpm = Column(Integer, nullable=True)
    instruments = Column(JSONB, nullable=True)
    mood = Column(String(100), nullable=True)
    references = Column(JSONB, nullable=True)
    visual_style = Column(JSONB, nullable=True)
    captions = Column(JSONB, nullable=True)
    copy_framework = Column(Text, nullable=True)
    atmosphere_to_dynamics = Column(JSONB, nullable=True)
    source_analysis = Column(JSONB, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False,
                        server_default=func.now(), onupdate=func.now())

    job = relationship(
        "VideoJob",
        primaryjoin="DnaScript.job_id == VideoJob.id",
        foreign_keys="[DnaScript.job_id]",
        back_populates="dna_script",
    )


# ---------------------------------------------------------------------------
# asset
# ---------------------------------------------------------------------------

class Asset(Base):
    __tablename__ = "asset"

    id = Column(UUID(as_uuid=False), primary_key=True, default=_uuid)
    job_id = Column(String(16), ForeignKey("video_job.id"), nullable=False)
    type = Column(
        Enum("image", "video", "music", "cover", "copy", name="asset_type"),
        nullable=False,
    )
    variant_index = Column(Integer, nullable=False, default=0)
    path = Column(Text, nullable=False)
    is_winner = Column(Boolean, nullable=False, default=False)
    is_rejected = Column(Boolean, nullable=False, default=False)
    qc_result_id = Column(UUID(as_uuid=False), ForeignKey("qc_result.id"), nullable=True)
    # 產物中繼資料（P1 建欄，A/B 兩軌共寫；鍵名凍結見接手說明 §4.3）：
    #   positive/negative/seed/round/score/role(intro|outro|variation|extension|contrast|clip)
    #   /parent/anchor_fallback。新增鍵先於 §4.3 登記。
    meta = Column(JSONB, nullable=False, default=dict)
    status = Column(
        Enum("candidate", "selected", "archived", name="asset_status"),
        nullable=False, default="candidate",
    )
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    job = relationship("VideoJob", back_populates="assets")
    qc_result = relationship("QcResult", back_populates="asset")

    __table_args__ = (
        Index("ix_asset_job_id", "job_id"),
        Index("ix_asset_type", "type"),
    )


# ---------------------------------------------------------------------------
# qc_result
# ---------------------------------------------------------------------------

class QcResult(Base):
    __tablename__ = "qc_result"

    id = Column(UUID(as_uuid=False), primary_key=True, default=_uuid)
    key = Column(String(10), nullable=True)
    bpm = Column(Float, nullable=True)
    lufs = Column(Float, nullable=True)
    clipping = Column(Boolean, nullable=True)
    silence = Column(Boolean, nullable=True)
    deviation_from_anchor = Column(Float, nullable=True)
    loop_score = Column(Float, nullable=True)          # 可循環性 0~1（P1/D6）
    passed = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    asset = relationship("Asset", back_populates="qc_result", uselist=False)


# ---------------------------------------------------------------------------
# provider
# ---------------------------------------------------------------------------

class Provider(Base):
    __tablename__ = "provider"

    id = Column(UUID(as_uuid=False), primary_key=True, default=_uuid)
    name = Column(String(50), nullable=False, unique=True)
    endpoint = Column(Text, nullable=False)
    api_key = Column(Text, nullable=True)             # NULL = 本地免金鑰
    is_active = Column(Boolean, nullable=False, default=True)
    models = Column(JSONB, nullable=False, default=list)  # ["model-name", ...]
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False,
                        server_default=func.now(), onupdate=func.now())

    roles = relationship("ModelRole", back_populates="provider")


# ---------------------------------------------------------------------------
# model_role  (角色 → 供應商 → 模型)
# ---------------------------------------------------------------------------

class ModelRole(Base):
    __tablename__ = "model_role"

    id = Column(UUID(as_uuid=False), primary_key=True, default=_uuid)
    role = Column(String(50), nullable=False, unique=True)
    provider_id = Column(UUID(as_uuid=False), ForeignKey("provider.id"), nullable=False)
    model = Column(String(100), nullable=False)
    is_active = Column(Boolean, nullable=False, default=True)
    updated_at = Column(DateTime(timezone=True), nullable=False,
                        server_default=func.now(), onupdate=func.now())

    provider = relationship("Provider", back_populates="roles")


# ---------------------------------------------------------------------------
# comfy_workflow
# ---------------------------------------------------------------------------

class ComfyWorkflow(Base):
    __tablename__ = "comfy_workflow"

    id = Column(UUID(as_uuid=False), primary_key=True, default=_uuid)
    name = Column(String(100), nullable=False, unique=True)
    task_type = Column(
        Enum("image", "video", "music", name="workflow_task_type"),
        nullable=False,
    )
    workflow_json = Column(JSONB, nullable=False, default=dict)
    # 模型單次可生成秒數上限（D-023），0=未設
    model_length_secs = Column(Integer, nullable=False, default=0)
    description = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False,
                        server_default=func.now(), onupdate=func.now())

    routing_rules = relationship("RoutingRule", back_populates="workflow")


# ---------------------------------------------------------------------------
# routing_rule
# ---------------------------------------------------------------------------

class RoutingRule(Base):
    __tablename__ = "routing_rule"

    id = Column(UUID(as_uuid=False), primary_key=True, default=_uuid)
    task_type = Column(String(50), nullable=False)
    genre = Column(String(50), nullable=True)           # NULL = 通配
    workflow_id = Column(UUID(as_uuid=False), ForeignKey("comfy_workflow.id"), nullable=False)
    endpoint = Column(Text, nullable=False)             # ComfyUI endpoint
    priority = Column(Integer, nullable=False, default=0)
    is_active = Column(Boolean, nullable=False, default=True)
    updated_at = Column(DateTime(timezone=True), nullable=False,
                        server_default=func.now(), onupdate=func.now())

    workflow = relationship("ComfyWorkflow", back_populates="routing_rules")

    __table_args__ = (
        Index("ix_routing_rule_task_type", "task_type"),
    )


# ---------------------------------------------------------------------------
# comfy_node  (生成工作站／節點；Part 2 節點管理 + Part 3 硬體監控共用，D-A)
# ---------------------------------------------------------------------------
# 節點是一等公民：ComfyUI / studio 等生成工作站。routing_rule.endpoint 仍為純文字
# （向後相容既有 seed），但前端新增/編輯路由時 endpoint 改從本表下拉選；硬體監控
# 與測試反應秒數都掛在節點上。soft 停用走 is_active（NG-008），不硬刪。

class ComfyNode(Base):
    __tablename__ = "comfy_node"

    id = Column(UUID(as_uuid=False), primary_key=True, default=_uuid)
    name = Column(String(80), nullable=False)            # 人類可讀，如 "工作站A / 192.168.1.216"
    endpoint = Column(Text, nullable=False, unique=True)  # http://192.168.1.216:8188
    kind = Column(String(20), nullable=False, default="comfyui")  # 'comfyui' | 'studio' | ...
    is_active = Column(Boolean, nullable=False, default=True)
    last_tested_at = Column(DateTime(timezone=True), nullable=True)
    last_latency_ms = Column(Float, nullable=True)        # 最近測試往返毫秒（給硬體監控/排序）
    note = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False,
                        server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("ix_comfy_node_is_active", "is_active"),
    )


# ---------------------------------------------------------------------------
# time_window
# ---------------------------------------------------------------------------

class TimeWindow(Base):
    __tablename__ = "time_window"

    id = Column(UUID(as_uuid=False), primary_key=True, default=_uuid)
    name = Column(String(20), nullable=False, unique=True)  # 尖峰/中間/離峰
    start_time = Column(Time, nullable=False)
    end_time = Column(Time, nullable=False)
    # allowed_levels: ["cpu_light", "gpu_interactive", "gpu_heavy"]
    allowed_levels = Column(JSONB, nullable=False, default=list)
    updated_at = Column(DateTime(timezone=True), nullable=False,
                        server_default=func.now(), onupdate=func.now())


# ---------------------------------------------------------------------------
# stoploss_config
# ---------------------------------------------------------------------------

class StoplossConfig(Base):
    __tablename__ = "stoploss_config"

    id = Column(UUID(as_uuid=False), primary_key=True, default=_uuid)
    loop_type = Column(
        Enum("selection", "nurturing", "qc", "dna", name="stoploss_loop_type"),
        nullable=False, unique=True,
    )
    max_iterations = Column(Integer, nullable=False, default=5)
    max_minutes = Column(Integer, nullable=False, default=30)
    updated_at = Column(DateTime(timezone=True), nullable=False,
                        server_default=func.now(), onupdate=func.now())


# ---------------------------------------------------------------------------
# schedule_config  (single row: id = 'default')
# ---------------------------------------------------------------------------

class ScheduleConfig(Base):
    __tablename__ = "schedule_config"

    id = Column(String(16), primary_key=True, default="default")
    enabled = Column(Boolean, nullable=False, default=True)
    daily_time = Column(Time, nullable=False, default=time(2, 0))
    max_queue_depth = Column(Integer, nullable=False, default=5)
    updated_at = Column(DateTime(timezone=True), nullable=False,
                        server_default=func.now(), onupdate=func.now())


# ---------------------------------------------------------------------------
# storage_library  (D-035)
# ---------------------------------------------------------------------------

class StorageLibrary(Base):
    __tablename__ = "storage_library"

    id = Column(UUID(as_uuid=False), primary_key=True, default=_uuid)
    label = Column(String(50), nullable=False)
    root_path = Column(Text, nullable=False, unique=True)
    priority = Column(Integer, nullable=False, default=0)
    is_active = Column(Boolean, nullable=False, default=True)
    near_full_pct = Column(Integer, nullable=False, default=90)
    status = Column(
        Enum("active", "offline", "full", name="library_status"),
        nullable=False, default="active",
    )
    marker_version = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    jobs = relationship("VideoJob", back_populates="library")

    __table_args__ = (
        Index("ix_storage_library_priority", "priority"),
        Index("ix_storage_library_status", "status"),
    )


# ---------------------------------------------------------------------------
# retention_config  (D-034)
# ---------------------------------------------------------------------------

class RetentionConfig(Base):
    __tablename__ = "retention_config"

    id = Column(UUID(as_uuid=False), primary_key=True, default=_uuid)
    tier = Column(
        Enum("rejected", "selected", "final", name="retention_tier"),
        nullable=False, unique=True,
    )
    days = Column(Integer, nullable=False)
    trigger = Column(
        Enum("upload", "complete", name="retention_trigger"),
        nullable=False,
    )
    enabled = Column(Boolean, nullable=False, default=True)


# ---------------------------------------------------------------------------
# system_kv  (通用 key-value 設定儲存，用於 gates 等小型設定；以原生 SQL 讀寫)
# ---------------------------------------------------------------------------

class SystemKv(Base):
    __tablename__ = "system_kv"

    key = Column(String(50), primary_key=True)
    value = Column(Text, nullable=False)


# ---------------------------------------------------------------------------
# hardware_sample  (S-026 Unit C：硬體低頻取樣，供 K 線歷史趨勢)
# ---------------------------------------------------------------------------

class HardwareSample(Base):
    __tablename__ = "hardware_sample"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    ts = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    cpu_pct = Column(Float, nullable=False)
    ram_pct = Column(Float, nullable=False)
    gpus = Column(JSONB, nullable=False, default=list)

    __table_args__ = (
        Index("ix_hardware_sample_ts", "ts"),
    )


# ---------------------------------------------------------------------------
# bench_run / bench_result  (比測台 / 統一實驗平台；S-035 / FR-100)
# ---------------------------------------------------------------------------
# 產線旁路工具：對多模型／LLM 用「相同條件」各跑一次、比指標、產生切換建議。
# 不是七階段第八站，主迴圈不撈。產物落 storage/_bench/（services/bench.py），
# 不進 projects/、不登記為 Asset → retention（D-034）天生 walk 不到、不清；
# 比測紀錄 soft delete（status→archived），絕不硬刪（NG-008）。

class BenchRun(Base):
    __tablename__ = "bench_run"

    id = Column(UUID(as_uuid=False), primary_key=True, default=_uuid)
    task_type = Column(
        Enum("intel", "image", "video", "music", name="bench_task_type"),
        nullable=False,
    )
    input_source = Column(
        Enum("manual", "project", "trending", name="bench_input_source"),
        nullable=False, default="manual",
    )
    input_ref = Column(Text, nullable=True)              # job_id（project）/ 主題 / null
    # 鎖定的共同條件（seed/長度/解析度/prompt/調速/簡報/熱點清單版本…）：相同條件比對的依據
    conditions = Column(JSONB, nullable=False, default=dict)
    winner_ref = Column(Text, nullable=True)             # 勝者 workflow_id 或 role/model（人工填，D-E）
    note = Column(Text, nullable=True)                   # 勝者理由
    # soft delete（NG-008）：比測紀錄不硬刪，狀態改 archived
    status = Column(
        Enum("active", "archived", name="bench_run_status"),
        nullable=False, default="active",
    )
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    results = relationship("BenchResult", back_populates="run")

    __table_args__ = (
        Index("ix_bench_run_task_type", "task_type"),
        Index("ix_bench_run_status", "status"),
    )


class BenchResult(Base):
    __tablename__ = "bench_result"

    id = Column(UUID(as_uuid=False), primary_key=True, default=_uuid)
    run_id = Column(UUID(as_uuid=False), ForeignKey("bench_run.id"), nullable=False)
    model_ref = Column(Text, nullable=False)             # workflow_id（生成）/ provider+model（LLM）
    gen_index = Column(Integer, nullable=False, default=0)   # 重新生成世代（S-040 用；本單元恆 0）
    # storage/_bench/<run_id>/<model>/genN/ 之下的產物絕對路徑陣列
    output_paths = Column(JSONB, nullable=False, default=list)
    metrics = Column(JSONB, nullable=False, default=dict)   # 各頁指標：frame_similarity/seam/評審分/命中…
    elapsed_secs = Column(Float, nullable=True)
    status = Column(
        Enum("queued", "running", "done", "failed", name="bench_result_status"),
        nullable=False, default="queued",
    )
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    run = relationship("BenchRun", back_populates="results")

    __table_args__ = (
        Index("ix_bench_result_run_id", "run_id"),
    )
