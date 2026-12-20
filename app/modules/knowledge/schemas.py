"""Pydantic schemas for Technical Knowledge Base documents and hybrid RAG search."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from app.models.domain import EquipmentCategory, KnowledgeDocumentStatus


class KnowledgeDocumentResponse(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    title: str
    equipment_id: uuid.UUID | None
    equipment_category: EquipmentCategory | None
    filename: str
    mime_type: str
    sha256: str
    byte_size: int
    page_count: int
    chunk_count: int
    status: KnowledgeDocumentStatus
    error_message: str | None
    download_url: str | None
    archived_at: datetime | None
    uploaded_by: uuid.UUID
    created_at: datetime
    updated_at: datetime


class KnowledgeDocumentListResponse(BaseModel):
    items: list[KnowledgeDocumentResponse]
    total: int
    active_count: int
    max_docs_per_org: int
    limit: int
    offset: int


class KnowledgeSearchHit(BaseModel):
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_title: str
    citation_id: str = Field(description="Exact handle for AI grounding: DOC:<8hex>:p<page>")
    equipment_id: uuid.UUID | None
    equipment_category: EquipmentCategory | None
    page_number: int | None
    section_heading: str | None
    content: str
    rrf_score: float


class KnowledgeSearchResponse(BaseModel):
    query: str
    hits: list[KnowledgeSearchHit]
