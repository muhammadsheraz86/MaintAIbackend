"""Domain ORM models (Equipment, Knowledge/RAG, Faults, AI, PM, Work Orders, Notifications)."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class EquipmentCategory(StrEnum):
    CENTRIFUGAL_PUMP = "Centrifugal Pump"
    ELECTRIC_MOTOR = "Electric Motor"
    COMPRESSOR = "Compressor"
    HEAT_EXCHANGER = "Heat Exchanger"
    GEARBOX = "Gearbox"
    BOILER = "Boiler"


class Department(StrEnum):
    UTILITIES = "Utilities"
    PRODUCTION = "Production"
    PROCESS = "Process"
    STEAM_PLANT = "Steam Plant"


class OperatingStatus(StrEnum):
    OPERATIONAL = "Operational"
    UNDER_MAINTENANCE = "Under Maintenance"
    INSPECTION_REQUIRED = "Inspection Required"
    CRITICAL = "Critical"


class KnowledgeDocumentStatus(StrEnum):
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class FaultStatus(StrEnum):
    DRAFT = "draft"
    SUBMITTED = "submitted"
    REVIEWED = "reviewed"


class AnalysisStatus(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class AnalysisStage(StrEnum):
    QUEUED = "queued"
    QUALITY = "quality"
    OBSERVING = "observing"
    ZOOM = "zoom"
    READINGS = "readings"
    RETRIEVING = "retrieving"
    REASONING = "reasoning"
    VALIDATING = "validating"
    READY = "ready"
    FAILED = "failed"


class AnalysisMode(StrEnum):
    STANDARD = "standard"
    THOROUGH = "thorough"


class WorkOrderPriority(StrEnum):
    HIGH = "High"
    MEDIUM = "Medium"
    LOW = "Low"


class WorkOrderStatus(StrEnum):
    PENDING_APPROVAL = "PENDING_APPROVAL"
    ASSIGNED = "ASSIGNED"
    IN_PROGRESS = "IN_PROGRESS"
    WAITING_FOR_PARTS = "WAITING_FOR_PARTS"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"


class NotificationCategory(StrEnum):
    CRITICAL = "critical"
    MAINTENANCE = "maintenance"
    WORK_ORDERS = "work_orders"
    APPROVALS = "approvals"


class NotificationSeverity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class NotificationEntityType(StrEnum):
    FAULT = "fault"
    WORK_ORDER = "work_order"
    MAINTENANCE = "maintenance"


class Equipment(Base):
    __tablename__ = "equipment"
    __table_args__ = (
        UniqueConstraint("id", "organization_id", name="uq_equipment_id_org"),
        Index(
            "uq_equipment_org_code_lower",
            "organization_id",
            text("lower(equipment_code)"),
            unique=True,
        ),
        CheckConstraint(
            "category IN ('Centrifugal Pump','Electric Motor','Compressor',"
            "'Heat Exchanger','Gearbox','Boiler')",
            name="ck_equipment_category",
        ),
        CheckConstraint(
            "department IN ('Utilities','Production','Process','Steam Plant')",
            name="ck_equipment_department",
        ),
        CheckConstraint(
            "operating_status IN ('Operational','Under Maintenance',"
            "'Inspection Required','Critical')",
            name="ck_equipment_operating_status",
        ),
        Index(
            "ix_equipment_org_filters",
            "organization_id",
            "archived_at",
            "operating_status",
            "department",
            "category",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    equipment_code: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(Text, nullable=False)
    department: Mapped[str] = mapped_column(Text, nullable=False)
    operating_status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="Operational"
    )
    installation_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    photo_public_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class KnowledgeDocument(Base):
    __tablename__ = "knowledge_documents"
    __table_args__ = (
        UniqueConstraint("id", "organization_id", name="uq_knowledge_docs_id_org"),
        ForeignKeyConstraint(
            ["equipment_id", "organization_id"],
            ["equipment.id", "equipment.organization_id"],
            name="fk_knowledge_docs_equipment_org",
            ondelete="RESTRICT",
        ),
        Index(
            "uq_knowledge_docs_org_sha_active",
            "organization_id",
            "sha256",
            unique=True,
            postgresql_where=text("archived_at IS NULL"),
        ),
        CheckConstraint(
            "equipment_category IS NULL OR equipment_category IN ('Centrifugal Pump',"
            "'Electric Motor','Compressor','Heat Exchanger','Gearbox','Boiler')",
            name="ck_knowledge_docs_category",
        ),
        CheckConstraint(
            "mime_type IN ('application/pdf','text/plain','text/markdown')",
            name="ck_knowledge_docs_mime",
        ),
        CheckConstraint(
            "byte_size > 0 AND byte_size <= 10485760",
            name="ck_knowledge_docs_byte_size",
        ),
        CheckConstraint(
            "chunk_count >= 0 AND chunk_count <= 250",
            name="ck_knowledge_docs_chunk_count",
        ),
        CheckConstraint(
            "status IN ('processing','ready','failed')",
            name="ck_knowledge_docs_status",
        ),
        Index(
            "ix_knowledge_docs_org_scope",
            "organization_id",
            "archived_at",
            "status",
            "equipment_id",
            "equipment_category",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(Text, nullable=False)
    equipment_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    equipment_category: Mapped[str | None] = mapped_column(Text, nullable=True)
    public_id: Mapped[str] = mapped_column(Text, nullable=False)
    filename: Mapped[str] = mapped_column(Text, nullable=False)
    mime_type: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str] = mapped_column(Text, nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    page_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="processing")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    uploaded_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class KnowledgeChunk(Base):
    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "document_id",
            "chunk_index",
            name="uq_knowledge_chunks_org_doc_idx",
        ),
        ForeignKeyConstraint(
            ["document_id", "organization_id"],
            ["knowledge_documents.id", "knowledge_documents.organization_id"],
            name="fk_knowledge_chunks_doc_org",
            ondelete="CASCADE",
        ),
        Index(
            "ix_knowledge_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
            postgresql_with={"m": 16, "ef_construction": 64},
        ),
        Index("ix_knowledge_chunks_search_tsv", "search_tsv", postgresql_using="gin"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    document_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    section_heading: Mapped[str | None] = mapped_column(Text, nullable=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    token_estimate: Mapped[int] = mapped_column(Integer, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(VECTOR(768), nullable=False)
    search_tsv: Mapped[Any] = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('english', coalesce(section_heading, '') || ' ' || content)",
            persisted=True,
        ),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class FaultReport(Base):
    __tablename__ = "fault_reports"
    __table_args__ = (
        UniqueConstraint("id", "organization_id", name="uq_fault_reports_id_org"),
        ForeignKeyConstraint(
            ["equipment_id", "organization_id"],
            ["equipment.id", "equipment.organization_id"],
            name="fk_fault_reports_equipment_org",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "status IN ('draft','submitted','reviewed')", name="ck_fault_reports_status"
        ),
        Index(
            "ix_fault_reports_org_status_eq_obs",
            "organization_id",
            "status",
            "equipment_id",
            text("observed_at DESC"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    equipment_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    reporter_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    symptoms: Mapped[str | None] = mapped_column(Text, nullable=True)
    parameters: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    prior_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    danger_flag: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="draft")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class FaultAttachment(Base):
    __tablename__ = "fault_attachments"
    __table_args__ = (
        UniqueConstraint("organization_id", "fault_id", "sha256", name="uq_fault_att_sha256"),
        ForeignKeyConstraint(
            ["fault_id", "organization_id"],
            ["fault_reports.id", "fault_reports.organization_id"],
            name="fk_fault_attachments_fault_org",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "mime_type IN ('image/jpeg','image/png','image/webp')",
            name="ck_fault_attachments_mime",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    fault_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    public_id: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str] = mapped_column(Text, nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    mime_type: Mapped[str] = mapped_column(Text, nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    quality_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    uploader_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AIAnalysis(Base):
    __tablename__ = "ai_analyses"
    __table_args__ = (
        UniqueConstraint("id", "organization_id", name="uq_ai_analyses_id_org"),
        UniqueConstraint(
            "organization_id", "fault_id", "attempt_no", name="uq_ai_analyses_org_fault_attempt"
        ),
        ForeignKeyConstraint(
            ["fault_id", "organization_id"],
            ["fault_reports.id", "fault_reports.organization_id"],
            name="fk_ai_analyses_fault_org",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "status IN ('queued','processing','ready','failed')",
            name="ck_ai_analyses_status",
        ),
        CheckConstraint(
            "stage IN ('queued','quality','observing','zoom','readings',"
            "'retrieving','reasoning','validating','ready','failed')",
            name="ck_ai_analyses_stage",
        ),
        CheckConstraint("mode IN ('standard','thorough')", name="ck_ai_analyses_mode"),
        Index(
            "ix_ai_analyses_org_fault_attempt",
            "organization_id",
            "fault_id",
            text("attempt_no DESC"),
        ),
        Index("ix_ai_analyses_org_status_created", "organization_id", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    fault_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="queued")
    stage: Mapped[str] = mapped_column(Text, nullable=False, server_default="queued")
    mode: Mapped[str] = mapped_column(Text, nullable=False, server_default="standard")
    provider: Mapped[str | None] = mapped_column(Text, nullable=True)
    observer_model: Mapped[str | None] = mapped_column(Text, nullable=True)
    reasoner_model: Mapped[str | None] = mapped_column(Text, nullable=True)
    embedding_model: Mapped[str | None] = mapped_column(Text, nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    input_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    retrieved_chunk_ids: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    structured_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    stage_timings_ms: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    error_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    verified_finding: Mapped[str | None] = mapped_column(Text, nullable=True)
    verified_evidence: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class TroubleshootingStep(Base):
    __tablename__ = "troubleshooting_steps"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "analysis_id",
            "step_index",
            name="uq_troubleshooting_steps_org_analysis_idx",
        ),
        ForeignKeyConstraint(
            ["analysis_id", "organization_id"],
            ["ai_analyses.id", "ai_analyses.organization_id"],
            name="fk_troubleshooting_steps_analysis_org",
            ondelete="CASCADE",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    analysis_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    step_index: Mapped[int] = mapped_column(Integer, nullable=False)
    checked: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    completed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class AnalysisMessage(Base):
    __tablename__ = "analysis_messages"
    __table_args__ = (
        ForeignKeyConstraint(
            ["analysis_id", "organization_id"],
            ["ai_analyses.id", "ai_analyses.organization_id"],
            name="fk_analysis_messages_analysis_org",
            ondelete="CASCADE",
        ),
        CheckConstraint("role IN ('user','assistant')", name="ck_analysis_messages_role"),
        Index(
            "ix_analysis_messages_org_analysis_created",
            "organization_id",
            "analysis_id",
            "created_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    analysis_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str | None] = mapped_column(Text, nullable=True)
    model: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PreventiveMaintenanceSchedule(Base):
    __tablename__ = "preventive_maintenance_schedules"
    __table_args__ = (
        ForeignKeyConstraint(
            ["equipment_id", "organization_id"],
            ["equipment.id", "equipment.organization_id"],
            name="fk_pm_equipment_org",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_pm_org_due_completed_eng",
            "organization_id",
            "due_date",
            "completed_at",
            "engineer_id",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    equipment_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    engineer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class WorkOrder(Base):
    __tablename__ = "work_orders"
    __table_args__ = (
        UniqueConstraint("organization_id", "sequence_no", name="uq_work_orders_org_seq"),
        UniqueConstraint("organization_id", "work_order_no", name="uq_work_orders_org_no"),
        ForeignKeyConstraint(
            ["equipment_id", "organization_id"],
            ["equipment.id", "equipment.organization_id"],
            name="fk_work_orders_equipment_org",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["source_fault_id", "organization_id"],
            ["fault_reports.id", "fault_reports.organization_id"],
            name="fk_work_orders_fault_org",
            ondelete="RESTRICT",
        ),
        CheckConstraint("btrim(issue) <> ''", name="ck_work_orders_issue_nonblank"),
        CheckConstraint("priority IN ('High','Medium','Low')", name="ck_work_orders_priority"),
        CheckConstraint(
            "status IN ('PENDING_APPROVAL','ASSIGNED','IN_PROGRESS',"
            "'WAITING_FOR_PARTS','COMPLETED','CANCELLED')",
            name="ck_work_orders_status",
        ),
        CheckConstraint(
            "downtime_hours IS NULL OR downtime_hours >= 0",
            name="ck_work_orders_downtime_nonneg",
        ),
        Index(
            "ix_work_orders_org_filters",
            "organization_id",
            "status",
            "priority",
            "assignee_id",
            "equipment_id",
            text("created_at DESC"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    work_order_no: Mapped[str] = mapped_column(Text, nullable=False)
    equipment_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    source_fault_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    issue: Mapped[str] = mapped_column(Text, nullable=False)
    priority: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="PENDING_APPROVAL")
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    assignee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    approved_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    downtime_hours: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    cancelled_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class WorkOrderCounter(Base):
    __tablename__ = "work_order_counters"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        primary_key=True,
    )
    next_number: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        ForeignKeyConstraint(
            ["equipment_id", "organization_id"],
            ["equipment.id", "equipment.organization_id"],
            name="fk_notifications_equipment_org",
            ondelete="SET NULL",
        ),
        CheckConstraint(
            "category IN ('critical','maintenance','work_orders','approvals')",
            name="ck_notifications_category",
        ),
        CheckConstraint(
            "severity IN ('info','warning','critical')",
            name="ck_notifications_severity",
        ),
        CheckConstraint(
            "entity_type IN ('fault','work_order','maintenance')",
            name="ck_notifications_entity_type",
        ),
        Index(
            "uq_notifications_dedupe",
            "organization_id",
            "recipient_user_id",
            "dedupe_key",
            unique=True,
            postgresql_where=text("dedupe_key IS NOT NULL"),
        ),
        Index(
            "ix_notifications_org_recipient_read_created",
            "organization_id",
            "recipient_user_id",
            "read_at",
            text("created_at DESC"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    recipient_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    category: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    entity_type: Mapped[str] = mapped_column(Text, nullable=False)
    entity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    equipment_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    dedupe_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
