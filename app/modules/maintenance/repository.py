"""SQLAlchemy repository with SQL timezone-derived PM status expressions."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

from sqlalchemy import ColumnElement, case, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import escape_like
from app.models.core import User
from app.models.domain import Department, Equipment, PreventiveMaintenanceSchedule
from app.modules.maintenance.policies import PMDerivedStatus
from app.modules.maintenance.schemas import PMSummaryCounts


def pm_status_expr(org_today_date: date) -> ColumnElement[str]:
    """SQL CASE expression computing PM status strictly in org-local calendar date."""
    tomorrow = org_today_date + timedelta(days=1)
    return case(
        (
            PreventiveMaintenanceSchedule.completed_at.is_not(None),
            literal(PMDerivedStatus.COMPLETED.value),
        ),
        (
            PreventiveMaintenanceSchedule.due_date <= org_today_date,
            literal(PMDerivedStatus.DUE_DATE.value),
        ),
        (
            PreventiveMaintenanceSchedule.due_date == tomorrow,
            literal(PMDerivedStatus.DUE_SOON.value),
        ),
        else_=literal(PMDerivedStatus.SCHEDULED.value),
    )


def pm_days_past_due_expr(org_today_date: date) -> ColumnElement[int]:
    """SQL expression for days_past_due (0 when completed or not yet past due)."""
    return case(
        (
            PreventiveMaintenanceSchedule.completed_at.is_not(None),
            literal(0),
        ),
        (
            PreventiveMaintenanceSchedule.due_date < org_today_date,
            literal(org_today_date) - PreventiveMaintenanceSchedule.due_date,
        ),
        else_=literal(0),
    )


async def get_pm_summary_counts(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    org_today_date: date,
) -> PMSummaryCounts:
    status_col = pm_status_expr(org_today_date)
    stmt = select(
        func.coalesce(
            func.sum(case((status_col == PMDerivedStatus.SCHEDULED.value, 1), else_=0)), 0
        ).label("scheduled"),
        func.coalesce(
            func.sum(case((status_col == PMDerivedStatus.DUE_SOON.value, 1), else_=0)), 0
        ).label("due_soon"),
        func.coalesce(
            func.sum(case((status_col == PMDerivedStatus.DUE_DATE.value, 1), else_=0)), 0
        ).label("due_date"),
        func.coalesce(
            func.sum(case((status_col == PMDerivedStatus.COMPLETED.value, 1), else_=0)), 0
        ).label("completed"),
    ).where(PreventiveMaintenanceSchedule.organization_id == organization_id)
    row = (await session.execute(stmt)).one()
    return PMSummaryCounts(
        scheduled=int(row.scheduled),
        due_soon=int(row.due_soon),
        due_date=int(row.due_date),
        completed=int(row.completed),
    )


async def list_pm_schedules(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    org_today_date: date,
    from_date: date | None,
    to_date: date | None,
    equipment_id: uuid.UUID | None,
    department: Department | None,
    status: PMDerivedStatus | None,
    q: str | None,
    limit: int,
    offset: int,
) -> tuple[list[tuple[PreventiveMaintenanceSchedule, str, str, str, str, str, int]], int]:
    status_col = pm_status_expr(org_today_date).label("derived_status")
    past_due_col = pm_days_past_due_expr(org_today_date).label("days_past_due")

    filters: list[Any] = [PreventiveMaintenanceSchedule.organization_id == organization_id]
    if from_date is not None:
        filters.append(PreventiveMaintenanceSchedule.due_date >= from_date)
    if to_date is not None:
        filters.append(PreventiveMaintenanceSchedule.due_date <= to_date)
    if equipment_id is not None:
        filters.append(PreventiveMaintenanceSchedule.equipment_id == equipment_id)
    if department is not None:
        filters.append(Equipment.department == department.value)
    if status is not None:
        filters.append(pm_status_expr(org_today_date) == status.value)
    if q and q.strip():
        pattern = f"%{escape_like(q.strip())}%"
        filters.append(
            or_(
                Equipment.equipment_code.ilike(pattern, escape="\\"),
                Equipment.name.ilike(pattern, escape="\\"),
                User.full_name.ilike(pattern, escape="\\"),
            )
        )

    total = int(
        (
            await session.execute(
                select(func.count(PreventiveMaintenanceSchedule.id))
                .join(
                    Equipment,
                    (Equipment.id == PreventiveMaintenanceSchedule.equipment_id)
                    & (Equipment.organization_id == PreventiveMaintenanceSchedule.organization_id),
                )
                .join(User, User.id == PreventiveMaintenanceSchedule.engineer_id)
                .where(*filters)
            )
        ).scalar_one()
    )

    stmt = (
        select(
            PreventiveMaintenanceSchedule,
            Equipment.equipment_code,
            Equipment.name,
            Equipment.department,
            User.full_name,
            status_col,
            past_due_col,
        )
        .join(
            Equipment,
            (Equipment.id == PreventiveMaintenanceSchedule.equipment_id)
            & (Equipment.organization_id == PreventiveMaintenanceSchedule.organization_id),
        )
        .join(User, User.id == PreventiveMaintenanceSchedule.engineer_id)
        .where(*filters)
        .order_by(PreventiveMaintenanceSchedule.due_date.asc(), Equipment.equipment_code.asc())
        .limit(limit)
        .offset(offset)
    )
    rows = [
        (r[0], str(r[1]), str(r[2]), str(r[3]), str(r[4]), str(r[5]), int(r[6] or 0))
        for r in (await session.execute(stmt)).all()
    ]
    return rows, total


async def get_pm_by_id(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    schedule_id: uuid.UUID,
    for_update: bool = False,
) -> tuple[PreventiveMaintenanceSchedule, str, str, str, str] | None:
    stmt = (
        select(
            PreventiveMaintenanceSchedule,
            Equipment.equipment_code,
            Equipment.name,
            Equipment.department,
            User.full_name,
        )
        .join(
            Equipment,
            (Equipment.id == PreventiveMaintenanceSchedule.equipment_id)
            & (Equipment.organization_id == PreventiveMaintenanceSchedule.organization_id),
        )
        .join(User, User.id == PreventiveMaintenanceSchedule.engineer_id)
        .where(
            PreventiveMaintenanceSchedule.organization_id == organization_id,
            PreventiveMaintenanceSchedule.id == schedule_id,
        )
    )
    if for_update:
        stmt = stmt.with_for_update(of=PreventiveMaintenanceSchedule)
    row = (await session.execute(stmt)).first()
    if row is None:
        return None
    return row[0], str(row[1]), str(row[2]), str(row[3]), str(row[4])
