"""SQLAlchemy repository and shared filter predicates for Equipment Register."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import ColumnElement, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import escape_like
from app.core.errors import AppError, ErrorCode
from app.models.domain import (
    Department,
    Equipment,
    EquipmentCategory,
    OperatingStatus,
    PreventiveMaintenanceSchedule,
    WorkOrder,
    WorkOrderStatus,
)
from app.modules.equipment.schemas import EquipmentSummaryCounts

_TERMINAL_WO_STATUSES = (WorkOrderStatus.COMPLETED.value, WorkOrderStatus.CANCELLED.value)


def build_equipment_filters(
    *,
    organization_id: uuid.UUID,
    include_archived: bool = False,
    archived_only: bool = False,
    category: EquipmentCategory | None = None,
    department: Department | None = None,
    operating_status: OperatingStatus | None = None,
    q: str | None = None,
) -> list[ColumnElement[bool]]:
    """Shared SQLAlchemy filter predicates reused by Equipment list and Dashboard."""
    filters: list[ColumnElement[bool]] = [Equipment.organization_id == organization_id]
    if archived_only:
        filters.append(Equipment.archived_at.is_not(None))
    elif not include_archived:
        filters.append(Equipment.archived_at.is_(None))
    if category is not None:
        filters.append(Equipment.category == category.value)
    if department is not None:
        filters.append(Equipment.department == department.value)
    if operating_status is not None:
        filters.append(Equipment.operating_status == operating_status.value)
    if q and q.strip():
        pattern = f"%{escape_like(q.strip())}%"
        filters.append(
            or_(
                Equipment.equipment_code.ilike(pattern, escape="\\"),
                Equipment.name.ilike(pattern, escape="\\"),
            )
        )
    return filters


async def get_equipment_summary_counts(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
) -> EquipmentSummaryCounts:
    """Compute the 5 non-archived Equipment KPI counts in a single SQL query."""
    base = build_equipment_filters(organization_id=organization_id, include_archived=False)
    stmt = select(
        func.count(Equipment.id).label("total"),
        func.coalesce(
            func.sum(
                case((Equipment.operating_status == OperatingStatus.OPERATIONAL.value, 1), else_=0)
            ),
            0,
        ).label("operational"),
        func.coalesce(
            func.sum(
                case(
                    (Equipment.operating_status == OperatingStatus.UNDER_MAINTENANCE.value, 1),
                    else_=0,
                )
            ),
            0,
        ).label("under_maintenance"),
        func.coalesce(
            func.sum(
                case(
                    (Equipment.operating_status == OperatingStatus.INSPECTION_REQUIRED.value, 1),
                    else_=0,
                )
            ),
            0,
        ).label("inspection_required"),
        func.coalesce(
            func.sum(
                case((Equipment.operating_status == OperatingStatus.CRITICAL.value, 1), else_=0)
            ),
            0,
        ).label("critical"),
    ).where(*base)
    row = (await session.execute(stmt)).one()
    return EquipmentSummaryCounts(
        total=int(row.total),
        operational=int(row.operational),
        under_maintenance=int(row.under_maintenance),
        inspection_required=int(row.inspection_required),
        critical=int(row.critical),
    )


async def list_equipment(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    include_archived: bool,
    archived_only: bool,
    category: EquipmentCategory | None,
    department: Department | None,
    operating_status: OperatingStatus | None,
    q: str | None,
    limit: int,
    offset: int,
) -> tuple[list[Equipment], int]:
    filters = build_equipment_filters(
        organization_id=organization_id,
        include_archived=include_archived,
        archived_only=archived_only,
        category=category,
        department=department,
        operating_status=operating_status,
        q=q,
    )
    total = int(
        (await session.execute(select(func.count(Equipment.id)).where(*filters))).scalar_one()
    )
    stmt = (
        select(Equipment)
        .where(*filters)
        .order_by(Equipment.equipment_code.asc())
        .limit(limit)
        .offset(offset)
    )
    rows = list((await session.execute(stmt)).scalars().all())
    return rows, total


async def get_equipment_by_id(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    equipment_id: uuid.UUID,
    for_update: bool = False,
) -> Equipment | None:
    stmt = select(Equipment).where(
        Equipment.organization_id == organization_id,
        Equipment.id == equipment_id,
    )
    if for_update:
        stmt = stmt.with_for_update()
    return (await session.execute(stmt)).scalar_one_or_none()


async def require_active_equipment(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    equipment_id: uuid.UUID,
) -> Equipment:
    """Shared guard for Faults, PM, Work Orders, and Knowledge Base.

    Returns 404 for missing/cross-tenant assets; 422 if asset is archived.
    """
    asset = await get_equipment_by_id(
        session, organization_id=organization_id, equipment_id=equipment_id
    )
    if asset is None:
        raise AppError(code=ErrorCode.NOT_FOUND, message="Equipment not found")
    if asset.archived_at is not None:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="Archived equipment cannot be selected for new records",
        )
    return asset


async def find_by_code_ci(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    equipment_code: str,
    exclude_id: uuid.UUID | None = None,
) -> Equipment | None:
    filters: list[Any] = [
        Equipment.organization_id == organization_id,
        func.lower(Equipment.equipment_code) == equipment_code.strip().lower(),
    ]
    if exclude_id is not None:
        filters.append(Equipment.id != exclude_id)
    stmt = select(Equipment).where(*filters)
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_archive_blocking_ids(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    equipment_id: uuid.UUID,
) -> tuple[list[uuid.UUID], list[uuid.UUID]]:
    pm_stmt = select(PreventiveMaintenanceSchedule.id).where(
        PreventiveMaintenanceSchedule.organization_id == organization_id,
        PreventiveMaintenanceSchedule.equipment_id == equipment_id,
        PreventiveMaintenanceSchedule.completed_at.is_(None),
    )
    wo_stmt = select(WorkOrder.id).where(
        WorkOrder.organization_id == organization_id,
        WorkOrder.equipment_id == equipment_id,
        WorkOrder.status.notin_(_TERMINAL_WO_STATUSES),
    )
    pm_ids = list((await session.execute(pm_stmt)).scalars().all())
    wo_ids = list((await session.execute(wo_stmt)).scalars().all())
    return pm_ids, wo_ids
