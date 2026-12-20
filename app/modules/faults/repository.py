"""SQLAlchemy repository and shared filter predicates for Fault Reports."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import ColumnElement, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.db import escape_like
from app.models.domain import AIAnalysis, AnalysisStatus, Equipment, FaultAttachment, FaultReport


def build_critical_fault_predicate(organization_id: uuid.UUID) -> ColumnElement[bool]:
    """Shared predicate for Critical Faults KPI & list filter (PRD v2.0 p.20).

    Critical fault = submitted report with danger_flag=true OR latest ready analysis
    whose structured_result->>'risk_level' == 'critical'.
    """
    latest_attempt_alias = aliased(AIAnalysis)
    latest_ready_attempt = (
        select(func.max(latest_attempt_alias.attempt_no))
        .where(
            latest_attempt_alias.organization_id == organization_id,
            latest_attempt_alias.fault_id == FaultReport.id,
            latest_attempt_alias.status == AnalysisStatus.READY.value,
        )
        .correlate(FaultReport)
        .scalar_subquery()
    )
    latest_critical = exists(
        select(1).where(
            AIAnalysis.organization_id == organization_id,
            AIAnalysis.fault_id == FaultReport.id,
            AIAnalysis.status == AnalysisStatus.READY.value,
            AIAnalysis.attempt_no == latest_ready_attempt,
            AIAnalysis.structured_result["risk_level"].astext == "critical",
        )
    )
    return (
        (FaultReport.organization_id == organization_id)
        & (FaultReport.status == "submitted")
        & or_(FaultReport.danger_flag.is_(True), latest_critical)
    )


async def list_faults(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    equipment_id: uuid.UUID | None,
    status: str | None,
    critical_only: bool,
    q: str | None,
    limit: int,
    offset: int,
) -> tuple[list[tuple[FaultReport, str, str]], int]:
    filters: list[Any] = [FaultReport.organization_id == organization_id]
    if equipment_id is not None:
        filters.append(FaultReport.equipment_id == equipment_id)
    if status is not None:
        filters.append(FaultReport.status == status)
    if critical_only:
        filters.append(build_critical_fault_predicate(organization_id))
    if q and q.strip():
        pattern = f"%{escape_like(q.strip())}%"
        filters.append(
            or_(
                FaultReport.symptoms.ilike(pattern, escape="\\"),
                Equipment.equipment_code.ilike(pattern, escape="\\"),
                Equipment.name.ilike(pattern, escape="\\"),
            )
        )

    total = int(
        (
            await session.execute(
                select(func.count(FaultReport.id))
                .join(
                    Equipment,
                    (Equipment.id == FaultReport.equipment_id)
                    & (Equipment.organization_id == FaultReport.organization_id),
                )
                .where(*filters)
            )
        ).scalar_one()
    )

    stmt = (
        select(FaultReport, Equipment.equipment_code, Equipment.name)
        .join(
            Equipment,
            (Equipment.id == FaultReport.equipment_id)
            & (Equipment.organization_id == FaultReport.organization_id),
        )
        .where(*filters)
        .order_by(FaultReport.observed_at.desc(), FaultReport.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    rows = [(r[0], str(r[1]), str(r[2])) for r in (await session.execute(stmt)).all()]
    return rows, total


async def get_fault_with_equipment(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    fault_id: uuid.UUID,
    for_update: bool = False,
) -> tuple[FaultReport, str, str] | None:
    stmt = (
        select(FaultReport, Equipment.equipment_code, Equipment.name)
        .join(
            Equipment,
            (Equipment.id == FaultReport.equipment_id)
            & (Equipment.organization_id == FaultReport.organization_id),
        )
        .where(
            FaultReport.organization_id == organization_id,
            FaultReport.id == fault_id,
        )
    )
    if for_update:
        stmt = stmt.with_for_update(of=FaultReport)
    row = (await session.execute(stmt)).first()
    if row is None:
        return None
    return row[0], str(row[1]), str(row[2])


async def list_attachments_for_faults(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    fault_ids: list[uuid.UUID],
) -> dict[uuid.UUID, list[FaultAttachment]]:
    if not fault_ids:
        return {}
    stmt = (
        select(FaultAttachment)
        .where(
            FaultAttachment.organization_id == organization_id,
            FaultAttachment.fault_id.in_(fault_ids),
        )
        .order_by(FaultAttachment.created_at.asc())
    )
    grouped: dict[uuid.UUID, list[FaultAttachment]] = {fid: [] for fid in fault_ids}
    for att in (await session.execute(stmt)).scalars().all():
        grouped.setdefault(att.fault_id, []).append(att)
    return grouped


async def count_attachments(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    fault_id: uuid.UUID,
) -> int:
    stmt = select(func.count(FaultAttachment.id)).where(
        FaultAttachment.organization_id == organization_id,
        FaultAttachment.fault_id == fault_id,
    )
    return int((await session.execute(stmt)).scalar_one())


async def get_attachment_by_sha(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    fault_id: uuid.UUID,
    sha256: str,
) -> FaultAttachment | None:
    stmt = select(FaultAttachment).where(
        FaultAttachment.organization_id == organization_id,
        FaultAttachment.fault_id == fault_id,
        FaultAttachment.sha256 == sha256,
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_attachment_by_id(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    fault_id: uuid.UUID,
    attachment_id: uuid.UUID,
) -> FaultAttachment | None:
    stmt = select(FaultAttachment).where(
        FaultAttachment.organization_id == organization_id,
        FaultAttachment.fault_id == fault_id,
        FaultAttachment.id == attachment_id,
    )
    return (await session.execute(stmt)).scalar_one_or_none()
