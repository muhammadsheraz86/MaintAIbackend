"""Global pg_trgm search router and schemas (/api/v1/search)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import escape_like
from app.core.tenancy import TenantContext, get_db_session, get_tenant_context
from app.models.domain import Equipment, FaultReport, KnowledgeDocument, WorkOrder

router = APIRouter(prefix="/search", tags=["search"])


class SearchResultItem(BaseModel):
    id: uuid.UUID
    entity_type: str
    title: str
    subtitle: str


class GlobalSearchResponse(BaseModel):
    query: str
    equipment: list[SearchResultItem]
    faults: list[SearchResultItem]
    work_orders: list[SearchResultItem]
    manuals: list[SearchResultItem]


@router.get(
    "",
    response_model=GlobalSearchResponse,
    operation_id="global_search",
    summary="Global search across authorized equipment, faults, work orders, and manuals",
)
async def global_search_endpoint(
    q: str = Query(..., min_length=1, max_length=120),
    limit_per_bucket: int = Query(default=5, ge=1, le=20),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
) -> GlobalSearchResponse:
    cleaned = q.strip()
    if not cleaned:
        return GlobalSearchResponse(query="", equipment=[], faults=[], work_orders=[], manuals=[])
    pattern = f"%{escape_like(cleaned)}%"
    org_id = tenant.organization_id

    eq_rows = (
        await session.execute(
            select(Equipment.id, Equipment.equipment_code, Equipment.name, Equipment.department)
            .where(
                Equipment.organization_id == org_id,
                Equipment.archived_at.is_(None),
                or_(
                    Equipment.equipment_code.ilike(pattern, escape="\\"),
                    Equipment.name.ilike(pattern, escape="\\"),
                ),
            )
            .order_by(Equipment.equipment_code.asc())
            .limit(limit_per_bucket)
        )
    ).all()

    fault_rows = (
        await session.execute(
            select(
                FaultReport.id,
                Equipment.equipment_code,
                FaultReport.symptoms,
                FaultReport.status,
            )
            .join(
                Equipment,
                (Equipment.id == FaultReport.equipment_id)
                & (Equipment.organization_id == FaultReport.organization_id),
            )
            .where(
                FaultReport.organization_id == org_id,
                or_(
                    FaultReport.symptoms.ilike(pattern, escape="\\"),
                    Equipment.equipment_code.ilike(pattern, escape="\\"),
                    Equipment.name.ilike(pattern, escape="\\"),
                ),
            )
            .order_by(FaultReport.observed_at.desc())
            .limit(limit_per_bucket)
        )
    ).all()

    wo_rows = (
        await session.execute(
            select(WorkOrder.id, WorkOrder.work_order_no, WorkOrder.issue, WorkOrder.status)
            .where(
                WorkOrder.organization_id == org_id,
                or_(
                    WorkOrder.work_order_no.ilike(pattern, escape="\\"),
                    WorkOrder.issue.ilike(pattern, escape="\\"),
                ),
            )
            .order_by(WorkOrder.created_at.desc())
            .limit(limit_per_bucket)
        )
    ).all()

    doc_rows = (
        await session.execute(
            select(KnowledgeDocument.id, KnowledgeDocument.title, KnowledgeDocument.filename)
            .where(
                KnowledgeDocument.organization_id == org_id,
                KnowledgeDocument.archived_at.is_(None),
                or_(
                    KnowledgeDocument.title.ilike(pattern, escape="\\"),
                    KnowledgeDocument.filename.ilike(pattern, escape="\\"),
                ),
            )
            .order_by(KnowledgeDocument.created_at.desc())
            .limit(limit_per_bucket)
        )
    ).all()

    return GlobalSearchResponse(
        query=cleaned,
        equipment=[
            SearchResultItem(
                id=r[0],
                entity_type="equipment",
                title=f"{r[1]} — {r[2]}",
                subtitle=str(r[3]),
            )
            for r in eq_rows
        ],
        faults=[
            SearchResultItem(
                id=r[0],
                entity_type="fault",
                title=f"{r[1]} fault report",
                subtitle=f"{r[3]}: {(r[2] or 'No symptom text')[:80]}",
            )
            for r in fault_rows
        ],
        work_orders=[
            SearchResultItem(
                id=r[0],
                entity_type="work_order",
                title=str(r[1]),
                subtitle=f"{r[3]}: {str(r[2])[:80]}",
            )
            for r in wo_rows
        ],
        manuals=[
            SearchResultItem(
                id=r[0],
                entity_type="knowledge_document",
                title=str(r[1]),
                subtitle=str(r[2]),
            )
            for r in doc_rows
        ],
    )
