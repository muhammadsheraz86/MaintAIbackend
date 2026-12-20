"""Initial MaintAI v2.1 schema, RLS policies, SECURITY DEFINER bootstrap functions, and grants.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-19
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import VECTOR
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TENANT_ORG_ID_TABLES: tuple[str, ...] = (
    "organization_members",
    "organization_invites",
    "equipment",
    "knowledge_documents",
    "knowledge_chunks",
    "fault_reports",
    "fault_attachments",
    "ai_analyses",
    "troubleshooting_steps",
    "analysis_messages",
    "preventive_maintenance_schedules",
    "work_orders",
    "work_order_counters",
    "notifications",
    "activity_logs",
    "idempotency_keys",
)


def upgrade() -> None:
    # 1. Extensions (migration owner role)
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    # 2. Global users & organizations
    op.create_table(
        "organizations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("industry", sa.Text(), nullable=False),
        sa.Column("timezone", sa.Text(), nullable=False, server_default="UTC"),
        sa.Column("logo_public_id", sa.Text(), nullable=True),
        sa.Column("is_demo", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )

    op.create_table(
        "users",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("clerk_user_id", sa.Text(), nullable=False, unique=True),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("full_name", sa.Text(), nullable=False),
        sa.Column("designation", sa.Text(), nullable=True),
        sa.Column("avatar_public_id", sa.Text(), nullable=True),
        sa.Column("theme", sa.Text(), nullable=False, server_default="light"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("email = lower(email)", name="ck_users_email_lower"),
        sa.CheckConstraint("theme IN ('light','dark','system')", name="ck_users_theme"),
    )

    op.create_table(
        "workspace_provision_keys",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("key", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("response_body", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("user_id", "key", name="uq_workspace_provision_keys_user_key"),
    )

    # 3. Membership, invites, audit & idempotency
    op.create_table(
        "organization_members",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="active"),
        sa.Column(
            "invited_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("invited_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "revoked_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("organization_id", "user_id", name="uq_org_members_org_user"),
        sa.CheckConstraint("role IN ('ENGINEER','MANAGER','ADMIN')", name="ck_org_members_role"),
        sa.CheckConstraint("status IN ('active','revoked')", name="ck_org_members_status"),
    )
    op.create_index(
        "ix_org_members_org_status_role",
        "organization_members",
        ["organization_id", "status", "role"],
    )

    op.create_table(
        "organization_invites",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("full_name", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("token_hash", sa.Text(), nullable=False, unique=True),
        sa.Column("clerk_invitation_id", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False, server_default="pending"),
        sa.Column(
            "invited_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("role IN ('ENGINEER','MANAGER','ADMIN')", name="ck_org_invites_role"),
        sa.CheckConstraint(
            "status IN ('pending','accepted','revoked','expired')", name="ck_org_invites_status"
        ),
        sa.CheckConstraint("email = lower(email)", name="ck_org_invites_email_lower"),
    )
    op.create_index(
        "ix_org_invites_org_status_email",
        "organization_invites",
        ["organization_id", "status", sa.text("lower(email)")],
    )

    op.create_table(
        "activity_logs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "actor_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("entity_type", sa.Text(), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("previous_state", sa.Text(), nullable=True),
        sa.Column("new_state", sa.Text(), nullable=True),
        sa.Column(
            "metadata", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column(
            "occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index(
        "ix_activity_logs_org_occurred",
        "activity_logs",
        ["organization_id", sa.text("occurred_at DESC")],
    )
    op.create_index(
        "ix_activity_logs_org_entity",
        "activity_logs",
        ["organization_id", "entity_type", "entity_id"],
    )

    op.create_table(
        "idempotency_keys",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("key", sa.String(128), nullable=False),
        sa.Column("route", sa.Text(), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column("response_body", postgresql.JSONB(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "organization_id", "user_id", "route", "key", name="uq_idempotency_org_user_route_key"
        ),
    )
    op.create_index("ix_idempotency_keys_expires", "idempotency_keys", ["expires_at"])

    # 4. Equipment
    op.create_table(
        "equipment",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("equipment_code", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column("department", sa.Text(), nullable=False),
        sa.Column("operating_status", sa.Text(), nullable=False, server_default="Operational"),
        sa.Column("installation_date", sa.Date(), nullable=True),
        sa.Column("photo_public_id", sa.Text(), nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("id", "organization_id", name="uq_equipment_id_org"),
        sa.CheckConstraint(
            "category IN ('Centrifugal Pump','Electric Motor','Compressor','Heat Exchanger','Gearbox','Boiler')",
            name="ck_equipment_category",
        ),
        sa.CheckConstraint(
            "department IN ('Utilities','Production','Process','Steam Plant')",
            name="ck_equipment_department",
        ),
        sa.CheckConstraint(
            "operating_status IN ('Operational','Under Maintenance','Inspection Required','Critical')",
            name="ck_equipment_operating_status",
        ),
    )
    op.create_index(
        "uq_equipment_org_code_lower",
        "equipment",
        ["organization_id", sa.text("lower(equipment_code)")],
        unique=True,
    )
    op.create_index(
        "ix_equipment_org_filters",
        "equipment",
        ["organization_id", "archived_at", "operating_status", "department", "category"],
    )
    op.execute(
        "CREATE INDEX ix_equipment_code_trgm ON equipment USING gin (equipment_code gin_trgm_ops)"
    )
    op.execute("CREATE INDEX ix_equipment_name_trgm ON equipment USING gin (name gin_trgm_ops)")

    # 5. Technical Knowledge Base (RAG)
    op.create_table(
        "knowledge_documents",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("equipment_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("equipment_category", sa.Text(), nullable=True),
        sa.Column("public_id", sa.Text(), nullable=False),
        sa.Column("filename", sa.Text(), nullable=False),
        sa.Column("mime_type", sa.Text(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("chunk_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.Text(), nullable=False, server_default="processing"),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "uploaded_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("id", "organization_id", name="uq_knowledge_docs_id_org"),
        sa.ForeignKeyConstraint(
            ["equipment_id", "organization_id"],
            ["equipment.id", "equipment.organization_id"],
            name="fk_knowledge_docs_equipment_org",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "equipment_category IS NULL OR equipment_category IN ('Centrifugal Pump','Electric Motor','Compressor','Heat Exchanger','Gearbox','Boiler')",
            name="ck_knowledge_docs_category",
        ),
        sa.CheckConstraint(
            "mime_type IN ('application/pdf','text/plain','text/markdown')",
            name="ck_knowledge_docs_mime",
        ),
        sa.CheckConstraint(
            "byte_size > 0 AND byte_size <= 10485760", name="ck_knowledge_docs_byte_size"
        ),
        sa.CheckConstraint(
            "chunk_count >= 0 AND chunk_count <= 250", name="ck_knowledge_docs_chunk_count"
        ),
        sa.CheckConstraint(
            "status IN ('processing','ready','failed')", name="ck_knowledge_docs_status"
        ),
    )
    op.create_index(
        "uq_knowledge_docs_org_sha_active",
        "knowledge_documents",
        ["organization_id", "sha256"],
        unique=True,
        postgresql_where=sa.text("archived_at IS NULL"),
    )
    op.create_index(
        "ix_knowledge_docs_org_scope",
        "knowledge_documents",
        ["organization_id", "archived_at", "status", "equipment_id", "equipment_category"],
    )
    op.execute(
        "CREATE INDEX ix_knowledge_docs_title_trgm ON knowledge_documents USING gin (title gin_trgm_ops)"
    )

    op.create_table(
        "knowledge_chunks",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=True),
        sa.Column("section_heading", sa.Text(), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("token_estimate", sa.Integer(), nullable=False),
        sa.Column("embedding", VECTOR(768), nullable=False),
        sa.Column(
            "search_tsv",
            postgresql.TSVECTOR(),
            sa.Computed(
                "to_tsvector('english', coalesce(section_heading, '') || ' ' || content)",
                persisted=True,
            ),
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "organization_id", "document_id", "chunk_index", name="uq_knowledge_chunks_org_doc_idx"
        ),
        sa.ForeignKeyConstraint(
            ["document_id", "organization_id"],
            ["knowledge_documents.id", "knowledge_documents.organization_id"],
            name="fk_knowledge_chunks_doc_org",
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "ix_knowledge_chunks_embedding_hnsw",
        "knowledge_chunks",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
        postgresql_with={"m": 16, "ef_construction": 64},
    )
    op.create_index(
        "ix_knowledge_chunks_search_tsv", "knowledge_chunks", ["search_tsv"], postgresql_using="gin"
    )

    # 6. Faults & AI Analyses
    op.create_table(
        "fault_reports",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("equipment_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "reporter_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("symptoms", sa.Text(), nullable=True),
        sa.Column("parameters", postgresql.JSONB(), nullable=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("prior_notes", sa.Text(), nullable=True),
        sa.Column("danger_flag", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("status", sa.Text(), nullable=False, server_default="draft"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("id", "organization_id", name="uq_fault_reports_id_org"),
        sa.ForeignKeyConstraint(
            ["equipment_id", "organization_id"],
            ["equipment.id", "equipment.organization_id"],
            name="fk_fault_reports_equipment_org",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "status IN ('draft','submitted','reviewed')", name="ck_fault_reports_status"
        ),
    )
    op.create_index(
        "ix_fault_reports_org_status_eq_obs",
        "fault_reports",
        ["organization_id", "status", "equipment_id", sa.text("observed_at DESC")],
    )
    op.execute(
        "CREATE INDEX ix_fault_reports_symptoms_trgm ON fault_reports USING gin (symptoms gin_trgm_ops)"
    )

    op.create_table(
        "fault_attachments",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("fault_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("public_id", sa.Text(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("mime_type", sa.Text(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("quality_result", postgresql.JSONB(), nullable=True),
        sa.Column(
            "uploader_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("organization_id", "fault_id", "sha256", name="uq_fault_att_sha256"),
        sa.ForeignKeyConstraint(
            ["fault_id", "organization_id"],
            ["fault_reports.id", "fault_reports.organization_id"],
            name="fk_fault_attachments_fault_org",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "mime_type IN ('image/jpeg','image/png','image/webp')", name="ck_fault_attachments_mime"
        ),
    )

    op.create_table(
        "ai_analyses",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("fault_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="queued"),
        sa.Column("stage", sa.Text(), nullable=False, server_default="queued"),
        sa.Column("mode", sa.Text(), nullable=False, server_default="standard"),
        sa.Column("provider", sa.Text(), nullable=True),
        sa.Column("observer_model", sa.Text(), nullable=True),
        sa.Column("reasoner_model", sa.Text(), nullable=True),
        sa.Column("embedding_model", sa.Text(), nullable=True),
        sa.Column("prompt_version", sa.Text(), nullable=True),
        sa.Column("input_snapshot", postgresql.JSONB(), nullable=False),
        sa.Column(
            "retrieved_chunk_ids",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("structured_result", postgresql.JSONB(), nullable=True),
        sa.Column(
            "stage_timings_ms",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column("verified_finding", sa.Text(), nullable=True),
        sa.Column("verified_evidence", sa.Text(), nullable=True),
        sa.Column(
            "reviewed_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("id", "organization_id", name="uq_ai_analyses_id_org"),
        sa.UniqueConstraint(
            "organization_id", "fault_id", "attempt_no", name="uq_ai_analyses_org_fault_attempt"
        ),
        sa.ForeignKeyConstraint(
            ["fault_id", "organization_id"],
            ["fault_reports.id", "fault_reports.organization_id"],
            name="fk_ai_analyses_fault_org",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "status IN ('queued','processing','ready','failed')", name="ck_ai_analyses_status"
        ),
        sa.CheckConstraint(
            "stage IN ('queued','quality','observing','zoom','readings','retrieving','reasoning','validating','ready','failed')",
            name="ck_ai_analyses_stage",
        ),
        sa.CheckConstraint("mode IN ('standard','thorough')", name="ck_ai_analyses_mode"),
    )
    op.create_index(
        "ix_ai_analyses_org_fault_attempt",
        "ai_analyses",
        ["organization_id", "fault_id", sa.text("attempt_no DESC")],
    )
    op.create_index(
        "ix_ai_analyses_org_status_created",
        "ai_analyses",
        ["organization_id", "status", "created_at"],
    )

    op.create_table(
        "troubleshooting_steps",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("analysis_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("step_index", sa.Integer(), nullable=False),
        sa.Column("checked", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column(
            "completed_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "organization_id",
            "analysis_id",
            "step_index",
            name="uq_troubleshooting_steps_org_analysis_idx",
        ),
        sa.ForeignKeyConstraint(
            ["analysis_id", "organization_id"],
            ["ai_analyses.id", "ai_analyses.organization_id"],
            name="fk_troubleshooting_steps_analysis_org",
            ondelete="CASCADE",
        ),
    )

    op.create_table(
        "analysis_messages",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("analysis_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column(
            "created_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(
            ["analysis_id", "organization_id"],
            ["ai_analyses.id", "ai_analyses.organization_id"],
            name="fk_analysis_messages_analysis_org",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("role IN ('user','assistant')", name="ck_analysis_messages_role"),
    )
    op.create_index(
        "ix_analysis_messages_org_analysis_created",
        "analysis_messages",
        ["organization_id", "analysis_id", "created_at"],
    )

    # 7. Preventive Maintenance, Work Orders, Notifications
    op.create_table(
        "preventive_maintenance_schedules",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("equipment_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "engineer_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "completed_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(
            ["equipment_id", "organization_id"],
            ["equipment.id", "equipment.organization_id"],
            name="fk_pm_equipment_org",
            ondelete="RESTRICT",
        ),
    )
    op.create_index(
        "ix_pm_org_due_completed_eng",
        "preventive_maintenance_schedules",
        ["organization_id", "due_date", "completed_at", "engineer_id"],
    )

    op.create_table(
        "work_order_counters",
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("next_number", sa.Integer(), nullable=False, server_default="1"),
    )

    op.create_table(
        "work_orders",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("sequence_no", sa.Integer(), nullable=False),
        sa.Column("work_order_no", sa.Text(), nullable=False),
        sa.Column("equipment_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_fault_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("issue", sa.Text(), nullable=False),
        sa.Column("priority", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="PENDING_APPROVAL"),
        sa.Column(
            "created_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "assignee_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "approved_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("downtime_hours", sa.Numeric(8, 2), nullable=True),
        sa.Column(
            "cancelled_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("organization_id", "sequence_no", name="uq_work_orders_org_seq"),
        sa.UniqueConstraint("organization_id", "work_order_no", name="uq_work_orders_org_no"),
        sa.ForeignKeyConstraint(
            ["equipment_id", "organization_id"],
            ["equipment.id", "equipment.organization_id"],
            name="fk_work_orders_equipment_org",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["source_fault_id", "organization_id"],
            ["fault_reports.id", "fault_reports.organization_id"],
            name="fk_work_orders_fault_org",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("btrim(issue) <> ''", name="ck_work_orders_issue_nonblank"),
        sa.CheckConstraint("priority IN ('High','Medium','Low')", name="ck_work_orders_priority"),
        sa.CheckConstraint(
            "status IN ('PENDING_APPROVAL','ASSIGNED','IN_PROGRESS','WAITING_FOR_PARTS','COMPLETED','CANCELLED')",
            name="ck_work_orders_status",
        ),
        sa.CheckConstraint(
            "downtime_hours IS NULL OR downtime_hours >= 0", name="ck_work_orders_downtime_nonneg"
        ),
    )
    op.create_index(
        "ix_work_orders_org_filters",
        "work_orders",
        [
            "organization_id",
            "status",
            "priority",
            "assignee_id",
            "equipment_id",
            sa.text("created_at DESC"),
        ],
    )
    op.execute(
        "CREATE INDEX ix_work_orders_no_trgm ON work_orders USING gin (work_order_no gin_trgm_ops)"
    )
    op.execute(
        "CREATE INDEX ix_work_orders_issue_trgm ON work_orders USING gin (issue gin_trgm_ops)"
    )

    op.create_table(
        "notifications",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "recipient_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column("severity", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("entity_type", sa.Text(), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("equipment_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("dedupe_key", sa.Text(), nullable=True),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(
            ["equipment_id", "organization_id"],
            ["equipment.id", "equipment.organization_id"],
            name="fk_notifications_equipment_org",
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            "category IN ('critical','maintenance','work_orders','approvals')",
            name="ck_notifications_category",
        ),
        sa.CheckConstraint(
            "severity IN ('info','warning','critical')", name="ck_notifications_severity"
        ),
        sa.CheckConstraint(
            "entity_type IN ('fault','work_order','maintenance')",
            name="ck_notifications_entity_type",
        ),
    )
    op.create_index(
        "uq_notifications_dedupe",
        "notifications",
        ["organization_id", "recipient_user_id", "dedupe_key"],
        unique=True,
        postgresql_where=sa.text("dedupe_key IS NOT NULL"),
    )
    op.create_index(
        "ix_notifications_org_recipient_read_created",
        "notifications",
        ["organization_id", "recipient_user_id", "read_at", sa.text("created_at DESC")],
    )

    # 8. Enable & FORCE Row Level Security on every tenant-owned table
    op.execute("ALTER TABLE organizations ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE organizations FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON organizations
        USING (id = NULLIF(current_setting('app.org_id', true), '')::uuid)
        WITH CHECK (id = NULLIF(current_setting('app.org_id', true), '')::uuid)
        """
    )

    # Deny direct runtime access to workspace_provision_keys (SECURITY DEFINER only)
    op.execute("ALTER TABLE workspace_provision_keys ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE workspace_provision_keys FORCE ROW LEVEL SECURITY")

    for tbl in _TENANT_ORG_ID_TABLES:
        op.execute(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY tenant_isolation ON {tbl}
            USING (organization_id = NULLIF(current_setting('app.org_id', true), '')::uuid)
            WITH CHECK (organization_id = NULLIF(current_setting('app.org_id', true), '')::uuid)
            """
        )

    # 9. SECURITY DEFINER bootstrap functions (owned by migration role)
    op.execute(
        """
        CREATE OR REPLACE FUNCTION fn_resolve_user_memberships(p_user_id uuid)
        RETURNS TABLE (
            member_id uuid,
            organization_id uuid,
            organization_name text,
            organization_industry text,
            organization_timezone text,
            organization_is_demo boolean,
            organization_logo_public_id text,
            role text,
            status text
        )
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
            SELECT
                m.id AS member_id,
                o.id AS organization_id,
                o.name AS organization_name,
                o.industry AS organization_industry,
                o.timezone AS organization_timezone,
                o.is_demo AS organization_is_demo,
                o.logo_public_id AS organization_logo_public_id,
                m.role,
                m.status
            FROM organization_members m
            JOIN organizations o ON o.id = m.organization_id
            WHERE m.user_id = p_user_id
            ORDER BY o.created_at ASC;
        $$;
        """
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION fn_claim_pending_invites(
            p_user_id uuid,
            p_verified_email text
        )
        RETURNS integer
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
        DECLARE
            v_email text := lower(btrim(p_verified_email));
            v_invite RECORD;
            v_claimed integer := 0;
            v_now timestamptz := now();
        BEGIN
            IF v_email = '' THEN
                RETURN 0;
            END IF;

            FOR v_invite IN
                SELECT id, organization_id, role, invited_by, created_at
                FROM organization_invites
                WHERE lower(email) = v_email
                  AND status = 'pending'
                  AND expires_at > v_now
                ORDER BY created_at ASC
                FOR UPDATE SKIP LOCKED
            LOOP
                IF NOT EXISTS (
                    SELECT 1 FROM organization_members
                    WHERE organization_id = v_invite.organization_id
                      AND user_id = p_user_id
                ) THEN
                    INSERT INTO organization_members (
                        id, organization_id, user_id, role, status,
                        invited_by, invited_at, created_at, updated_at
                    ) VALUES (
                        gen_random_uuid(), v_invite.organization_id, p_user_id,
                        v_invite.role, 'active', v_invite.invited_by,
                        v_invite.created_at, v_now, v_now
                    );

                    UPDATE organization_invites
                    SET status = 'accepted', accepted_at = v_now
                    WHERE id = v_invite.id;

                    INSERT INTO activity_logs (
                        id, organization_id, actor_id, entity_type, entity_id,
                        action, previous_state, new_state, metadata, occurred_at
                    ) VALUES (
                        gen_random_uuid(), v_invite.organization_id, p_user_id,
                        'member', p_user_id, 'invite_accepted', 'pending', 'active',
                        jsonb_build_object('invite_id', v_invite.id, 'role', v_invite.role),
                        v_now
                    );

                    v_claimed := v_claimed + 1;
                ELSE
                    UPDATE organization_invites
                    SET status = 'accepted', accepted_at = v_now
                    WHERE id = v_invite.id;
                END IF;
            END LOOP;

            RETURN v_claimed;
        END;
        $$;
        """
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION fn_provision_workspace(
            p_user_id uuid,
            p_name text,
            p_industry text,
            p_timezone text,
            p_idempotency_key text DEFAULT NULL,
            p_request_hash text DEFAULT NULL
        )
        RETURNS jsonb
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
        DECLARE
            v_now timestamptz := now();
            v_existing workspace_provision_keys%ROWTYPE;
            v_org_id uuid := gen_random_uuid();
            v_member_id uuid := gen_random_uuid();
            v_key text := NULLIF(btrim(coalesce(p_idempotency_key, '')), '');
            v_response jsonb;
        BEGIN
            IF v_key IS NOT NULL THEN
                SELECT * INTO v_existing
                FROM workspace_provision_keys
                WHERE user_id = p_user_id AND key = v_key
                FOR UPDATE;

                IF FOUND THEN
                    IF v_existing.request_hash <> coalesce(p_request_hash, '') THEN
                        RAISE EXCEPTION 'IDEMPOTENCY_CONFLICT' USING ERRCODE = 'P0409';
                    END IF;
                    RETURN v_existing.response_body || jsonb_build_object('replayed', true);
                END IF;
            END IF;

            INSERT INTO organizations (
                id, name, industry, timezone, is_demo, created_at, updated_at
            ) VALUES (
                v_org_id, btrim(p_name), btrim(p_industry), btrim(p_timezone),
                false, v_now, v_now
            );

            INSERT INTO organization_members (
                id, organization_id, user_id, role, status, created_at, updated_at
            ) VALUES (
                v_member_id, v_org_id, p_user_id, 'ADMIN', 'active', v_now, v_now
            );

            INSERT INTO work_order_counters (organization_id, next_number)
            VALUES (v_org_id, 1);

            INSERT INTO activity_logs (
                id, organization_id, actor_id, entity_type, entity_id,
                action, previous_state, new_state, metadata, occurred_at
            ) VALUES (
                gen_random_uuid(), v_org_id, p_user_id, 'organization', v_org_id,
                'workspace_provisioned', NULL, 'active',
                jsonb_build_object('name', btrim(p_name), 'timezone', btrim(p_timezone)),
                v_now
            );

            v_response := jsonb_build_object(
                'organization_id', v_org_id,
                'member_id', v_member_id,
                'name', btrim(p_name),
                'industry', btrim(p_industry),
                'timezone', btrim(p_timezone),
                'role', 'ADMIN',
                'is_demo', false,
                'created_at', v_now,
                'replayed', false
            );

            IF v_key IS NOT NULL THEN
                INSERT INTO workspace_provision_keys (
                    id, user_id, key, request_hash, organization_id, response_body, created_at
                ) VALUES (
                    gen_random_uuid(), p_user_id, v_key, coalesce(p_request_hash, ''),
                    v_org_id, v_response, v_now
                );
            END IF;

            RETURN v_response;
        END;
        $$;
        """
    )

    # 10. Least-privilege grants for app_runtime (conditional so offline/owner-only runs succeed cleanly)
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_runtime') THEN
                GRANT USAGE ON SCHEMA public TO app_runtime;
                GRANT SELECT, INSERT, UPDATE ON users TO app_runtime;
                GRANT SELECT, UPDATE ON organizations TO app_runtime;
                GRANT SELECT, INSERT, UPDATE, DELETE ON
                    organization_members,
                    organization_invites,
                    equipment,
                    knowledge_documents,
                    knowledge_chunks,
                    fault_reports,
                    fault_attachments,
                    ai_analyses,
                    troubleshooting_steps,
                    analysis_messages,
                    preventive_maintenance_schedules,
                    work_orders,
                    work_order_counters,
                    notifications,
                    idempotency_keys
                TO app_runtime;

                -- Append-only audit log
                GRANT SELECT, INSERT ON activity_logs TO app_runtime;
                REVOKE UPDATE, DELETE ON activity_logs FROM app_runtime;

                -- Pre-tenant idempotency table is SECURITY DEFINER only
                REVOKE ALL ON workspace_provision_keys FROM app_runtime;

                -- Restrict bootstrap functions to app_runtime only
                REVOKE ALL ON FUNCTION fn_resolve_user_memberships(uuid) FROM PUBLIC;
                REVOKE ALL ON FUNCTION fn_claim_pending_invites(uuid, text) FROM PUBLIC;
                REVOKE ALL ON FUNCTION fn_provision_workspace(uuid, text, text, text, text, text) FROM PUBLIC;
                GRANT EXECUTE ON FUNCTION fn_resolve_user_memberships(uuid) TO app_runtime;
                GRANT EXECUTE ON FUNCTION fn_claim_pending_invites(uuid, text) TO app_runtime;
                GRANT EXECUTE ON FUNCTION fn_provision_workspace(uuid, text, text, text, text, text) TO app_runtime;
            ELSE
                RAISE NOTICE 'Role app_runtime does not exist yet. Run scripts/setup_db_role.sql then re-apply grants.';
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS fn_provision_workspace(uuid, text, text, text, text, text)")
    op.execute("DROP FUNCTION IF EXISTS fn_claim_pending_invites(uuid, text)")
    op.execute("DROP FUNCTION IF EXISTS fn_resolve_user_memberships(uuid)")
    for tbl in (
        "notifications",
        "work_orders",
        "work_order_counters",
        "preventive_maintenance_schedules",
        "analysis_messages",
        "troubleshooting_steps",
        "ai_analyses",
        "fault_attachments",
        "fault_reports",
        "knowledge_chunks",
        "knowledge_documents",
        "equipment",
        "idempotency_keys",
        "activity_logs",
        "organization_invites",
        "organization_members",
        "workspace_provision_keys",
        "users",
        "organizations",
    ):
        op.drop_table(tbl)
