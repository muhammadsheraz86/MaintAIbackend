"""SQLAlchemy repository for Work Orders, atomic counter allocation, and KPI counts."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import case, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.db import escape_like
from app.models.core import ActivityLog, MemberRole, MemberStatus, OrganizationMember, User
from app.models.domain import (
    Equipment,
    FaultReport,
    WorkOrder,
    WorkOrderPriority,
    WorkOrderStatus,
)
from app.modules.work_orders.schemas import WOHistoryEvent, WOSummaryCounts


async def allocate_next_sequence(session: AsyncSession, *, organization_id: uuid.UUID) -> int:
    """Atomically increment per-org work_order_counters inside the insert transaction."""
    result = await session.execute(
        text(
            """
            INSERT INTO work_order_counters (organization_id, next_number)
            VALUES (:org_id, 2)
            ON CONFLICT (organization_id)
            DO UPDATE SET next_number = work_order_counters.next_number + 1
            RETURNING next_number - 1 AS seq
            """
        ),
        {"org_id": organization_id},
    )
    return int(result.scalar_one())


async def get_wo_summary_counts(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
) -> WOSummaryCounts:
    stmt = select(
        func.coalesce(
            func.sum(
                case((WorkOrder.status == WorkOrderStatus.PENDING_APPROVAL.value, 1), else_=0)
            ),
            0,
        ).label("pending_approval"),
        func.coalesce(
            func.sum(case((WorkOrder.status == WorkOrderStatus.ASSIGNED.value, 1), else_=0)), 0
        ).label("assigned"),
        func.coalesce(
            func.sum(case((WorkOrder.status == WorkOrderStatus.IN_PROGRESS.value, 1), else_=0)), 0
        ).label("in_progress"),
        func.coalesce(
            func.sum(
                case((WorkOrder.status == WorkOrderStatus.WAITING_FOR_PARTS.value, 1), else_=0)
            ),
            0,
        ).label("waiting_for_parts"),
        func.coalesce(
            func.sum(case((WorkOrder.status == WorkOrderStatus.COMPLETED.value, 1), else_=0)), 0
        ).label("completed"),
        func.coalesce(
            func.sum(case((WorkOrder.status == WorkOrderStatus.CANCELLED.value, 1), else_=0)), 0
        ).label("cancelled"),
    ).where(WorkOrder.organization_id == organization_id)
    row = (await session.execute(stmt)).one()
    return WOSummaryCounts(
        pending_approval=int(row.pending_approval),
        assigned=int(row.assigned),
        in_progress=int(row.in_progress),
        waiting_for_parts=int(row.waiting_for_parts),
        completed=int(row.completed),
        cancelled=int(row.cancelled),
    )


async def list_work_orders(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    equipment_id: uuid.UUID | None,
    priority: WorkOrderPriority | None,
    status: WorkOrderStatus | None,
    open_only: bool,
    assignee_id: uuid.UUID | None,
    q: str | None,
    limit: int,
    offset: int,
) -> tuple[list[tuple[WorkOrder, str, str, str, str, str | None]], int]:
    creator = aliased(User)
    assignee = aliased(User)

    filters: list[Any] = [WorkOrder.organization_id == organization_id]
    if equipment_id is not None:
        filters.append(WorkOrder.equipment_id == equipment_id)
    if priority is not None:
        filters.append(WorkOrder.priority == priority.value)
    if status is not None:
        filters.append(WorkOrder.status == status.value)
    elif open_only:
        filters.append(
            WorkOrder.status.notin_(
                (WorkOrderStatus.COMPLETED.value, WorkOrderStatus.CANCELLED.value)
            )
        )
    if assignee_id is not None:
        filters.append(WorkOrder.assignee_id == assignee_id)
    if q and q.strip():
        pattern = f"%{escape_like(q.strip())}%"
        filters.append(
            or_(
                WorkOrder.work_order_no.ilike(pattern, escape="\\"),
                WorkOrder.issue.ilike(pattern, escape="\\"),
                Equipment.equipment_code.ilike(pattern, escape="\\"),
                Equipment.name.ilike(pattern, escape="\\"),
            )
        )

    total = int(
        (
            await session.execute(
                select(func.count(WorkOrder.id))
                .join(
                    Equipment,
                    (Equipment.id == WorkOrder.equipment_id)
                    & (Equipment.organization_id == WorkOrder.organization_id),
                )
                .where(*filters)
            )
        ).scalar_one()
    )

    stmt = (
        select(
            WorkOrder,
            Equipment.equipment_code,
            Equipment.name,
            Equipment.department,
            creator.full_name,
            assignee.full_name,
        )
        .join(
            Equipment,
            (Equipment.id == WorkOrder.equipment_id)
            & (Equipment.organization_id == WorkOrder.organization_id),
        )
        .join(creator, creator.id == WorkOrder.created_by)
        .outerjoin(assignee, assignee.id == WorkOrder.assignee_id)
        .where(*filters)
        .order_by(WorkOrder.created_at.desc(), WorkOrder.sequence_no.desc())
        .limit(limit)
        .offset(offset)
    )
    rows = [
        (r[0], str(r[1]), str(r[2]), str(r[3]), str(r[4]), str(r[5]) if r[5] is not None else None)
        for r in (await session.execute(stmt)).all()
    ]
    return rows, total


async def get_work_order_detail(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    work_order_id: uuid.UUID,
    for_update: bool = False,
) -> tuple[WorkOrder, str, str, str, str, str | None] | None:
    creator = aliased(User)
    assignee = aliased(User)
    stmt = (
        select(
            WorkOrder,
            Equipment.equipment_code,
            Equipment.name,
            Equipment.department,
            creator.full_name,
            assignee.full_name,
        )
        .join(
            Equipment,
            (Equipment.id == WorkOrder.equipment_id)
            & (Equipment.organization_id == WorkOrder.organization_id),
        )
        .join(creator, creator.id == WorkOrder.created_by)
        .outerjoin(assignee, assignee.id == WorkOrder.assignee_id)
        .where(
            WorkOrder.organization_id == organization_id,
            WorkOrder.id == work_order_id,
        )
    )
    if for_update:
        stmt = stmt.with_for_update(of=WorkOrder)
    row = (await session.execute(stmt)).first()
    if row is None:
        return None
    return (
        row[0],
        str(row[1]),
        str(row[2]),
        str(row[3]),
        str(row[4]),
        str(row[5]) if row[5] is not None else None,
    )


async def get_wo_history(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    work_order_id: uuid.UUID,
) -> list[WOHistoryEvent]:
    stmt = (
        select(ActivityLog, User.full_name)
        .outerjoin(User, User.id == ActivityLog.actor_id)
        .where(
            ActivityLog.organization_id == organization_id,
            ActivityLog.entity_type == "work_order",
            ActivityLog.entity_id == work_order_id,
        )
        .order_by(ActivityLog.occurred_at.asc())
    )
    rows = (await session.execute(stmt)).all()
    return [
        WOHistoryEvent(
            id=log.id,
            actor_id=log.actor_id,
            actor_name=actor_name,
            action=log.action,
            previous_state=log.previous_state,
            new_state=log.new_state,
            metadata=dict(log.metadata_json or {}),
            occurred_at=log.occurred_at,
        )
        for log, actor_name in rows
    ]


async def get_active_engineer(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    engineer_id: uuid.UUID,
) -> User | None:
    stmt = (
        select(User)
        .join(OrganizationMember, OrganizationMember.user_id == User.id)
        .where(
            OrganizationMember.organization_id == organization_id,
            OrganizationMember.user_id == engineer_id,
            OrganizationMember.role == MemberRole.ENGINEER.value,
            OrganizationMember.status == MemberStatus.ACTIVE.value,
        )
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_source_fault_in_org(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    fault_id: uuid.UUID,
) -> FaultReport | None:
    stmt = select(FaultReport).where(
        FaultReport.organization_id == organization_id,
        FaultReport.id == fault_id,
    )
    return (await session.execute(stmt)).scalar_one_or_none()
