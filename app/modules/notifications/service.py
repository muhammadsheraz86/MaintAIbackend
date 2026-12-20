"""Notification engine: transactional event triggers, deduped PM sync, and bell popover API."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock, org_today
from app.core.errors import AppError, ErrorCode
from app.core.tenancy import TenantContext
from app.models.core import MemberRole, MemberStatus, OrganizationMember
from app.models.domain import (
    Equipment,
    Notification,
    NotificationCategory,
    NotificationEntityType,
    NotificationSeverity,
    PreventiveMaintenanceSchedule,
    WorkOrder,
    WorkOrderStatus,
)
from app.modules.notifications.schemas import (
    MarkAllReadResponse,
    NotificationFilterCategory,
    NotificationItem,
    NotificationPopoverResponse,
    UnreadCountResponse,
)


async def _active_user_ids_by_roles(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    roles: tuple[MemberRole, ...],
    exclude_user_id: uuid.UUID | None = None,
) -> list[uuid.UUID]:
    role_values = [r.value for r in roles]
    stmt = select(OrganizationMember.user_id).where(
        OrganizationMember.organization_id == organization_id,
        OrganizationMember.status == MemberStatus.ACTIVE.value,
        OrganizationMember.role.in_(role_values),
    )
    if exclude_user_id is not None:
        stmt = stmt.where(OrganizationMember.user_id != exclude_user_id)
    return list((await session.execute(stmt)).scalars().all())


async def _insert_deduped(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    recipient_user_ids: list[uuid.UUID],
    category: NotificationCategory,
    severity: NotificationSeverity,
    title: str,
    body: str,
    entity_type: NotificationEntityType,
    entity_id: uuid.UUID,
    equipment_id: uuid.UUID | None,
    dedupe_key: str | None,
    clock: Clock,
) -> None:
    if not recipient_user_ids:
        return
    now = clock.now_utc()
    unique_recipients = list(dict.fromkeys(recipient_user_ids))
    values = [
        {
            "id": uuid.uuid4(),
            "organization_id": organization_id,
            "recipient_user_id": uid,
            "category": category.value,
            "severity": severity.value,
            "title": title,
            "body": body,
            "entity_type": entity_type.value,
            "entity_id": entity_id,
            "equipment_id": equipment_id,
            "dedupe_key": dedupe_key,
            "read_at": None,
            "created_at": now,
        }
        for uid in unique_recipients
    ]
    stmt = pg_insert(Notification).values(values)
    if dedupe_key is not None:
        stmt = stmt.on_conflict_do_nothing(
            index_elements=["organization_id", "recipient_user_id", "dedupe_key"],
            index_where=Notification.dedupe_key.is_not(None),
        )
    await session.execute(stmt)


async def notify_critical_fault(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    fault_id: uuid.UUID,
    equipment_id: uuid.UUID,
    equipment_code: str,
    clock: Clock,
) -> None:
    """Notify active Managers & Engineers on critical/hazard fault (excluding actor)."""
    recipients = await _active_user_ids_by_roles(
        session,
        organization_id=organization_id,
        roles=(MemberRole.MANAGER, MemberRole.ENGINEER),
        exclude_user_id=actor_user_id,
    )
    await _insert_deduped(
        session,
        organization_id=organization_id,
        recipient_user_ids=recipients,
        category=NotificationCategory.CRITICAL,
        severity=NotificationSeverity.CRITICAL,
        title=f"{equipment_code} — Critical Fault Reported",
        body="Suspected immediate danger flagged. Follow stop-work and site escalation procedures.",
        entity_type=NotificationEntityType.FAULT,
        entity_id=fault_id,
        equipment_id=equipment_id,
        dedupe_key=f"fault_crit:{fault_id}",
        clock=clock,
    )


async def notify_ai_critical_risk(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    analysis_id: uuid.UUID,
    fault_id: uuid.UUID,
    equipment_id: uuid.UUID,
    equipment_code: str,
    clock: Clock,
) -> None:
    """Notify active Managers & Engineers when AI analysis classifies risk as critical."""
    recipients = await _active_user_ids_by_roles(
        session,
        organization_id=organization_id,
        roles=(MemberRole.MANAGER, MemberRole.ENGINEER),
    )
    await _insert_deduped(
        session,
        organization_id=organization_id,
        recipient_user_ids=recipients,
        category=NotificationCategory.CRITICAL,
        severity=NotificationSeverity.CRITICAL,
        title=f"{equipment_code} — Critical Risk Escalation",
        body="AI analysis flagged critical risk requiring immediate authorized review.",
        entity_type=NotificationEntityType.FAULT,
        entity_id=fault_id,
        equipment_id=equipment_id,
        dedupe_key=f"ai_crit:{analysis_id}",
        clock=clock,
    )


async def notify_wo_pending_approval(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    work_order_id: uuid.UUID,
    work_order_no: str,
    equipment_id: uuid.UUID,
    equipment_code: str,
    clock: Clock,
) -> None:
    """Notify active Managers when a new Work Order awaits approval."""
    managers = await _active_user_ids_by_roles(
        session,
        organization_id=organization_id,
        roles=(MemberRole.MANAGER,),
    )
    await _insert_deduped(
        session,
        organization_id=organization_id,
        recipient_user_ids=managers,
        category=NotificationCategory.APPROVALS,
        severity=NotificationSeverity.WARNING,
        title=f"{work_order_no} — Approval Required",
        body=f"New work order for {equipment_code} is awaiting manager approval and assignment.",
        entity_type=NotificationEntityType.WORK_ORDER,
        entity_id=work_order_id,
        equipment_id=equipment_id,
        dedupe_key=f"wo_approval:{work_order_id}",
        clock=clock,
    )


async def notify_wo_assigned(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    work_order_id: uuid.UUID,
    work_order_no: str,
    equipment_id: uuid.UUID,
    equipment_code: str,
    assignee_user_id: uuid.UUID,
    clock: Clock,
) -> None:
    """Notify the assigned Engineer after manager approval."""
    await _insert_deduped(
        session,
        organization_id=organization_id,
        recipient_user_ids=[assignee_user_id],
        category=NotificationCategory.WORK_ORDERS,
        severity=NotificationSeverity.INFO,
        title=f"{work_order_no} — Assigned to You",
        body=f"Work order for {equipment_code} has been approved and assigned to you.",
        entity_type=NotificationEntityType.WORK_ORDER,
        entity_id=work_order_id,
        equipment_id=equipment_id,
        dedupe_key=f"wo_assigned:{work_order_id}:{assignee_user_id}",
        clock=clock,
    )


async def notify_wo_terminal(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    work_order_id: uuid.UUID,
    work_order_no: str,
    equipment_id: uuid.UUID,
    equipment_code: str,
    creator_user_id: uuid.UUID,
    assignee_user_id: uuid.UUID | None,
    new_status: WorkOrderStatus,
    clock: Clock,
) -> None:
    """Notify active Managers + creator/assignee on completion or cancellation (excluding actor)."""
    managers = await _active_user_ids_by_roles(
        session,
        organization_id=organization_id,
        roles=(MemberRole.MANAGER,),
    )
    candidates = [*managers, creator_user_id]
    if assignee_user_id is not None:
        candidates.append(assignee_user_id)
    recipients = [uid for uid in candidates if uid != actor_user_id]
    verb = "Completed" if new_status == WorkOrderStatus.COMPLETED else "Cancelled"
    await _insert_deduped(
        session,
        organization_id=organization_id,
        recipient_user_ids=recipients,
        category=NotificationCategory.WORK_ORDERS,
        severity=NotificationSeverity.INFO,
        title=f"{work_order_no} — {verb}",
        body=f"Work order for {equipment_code} was marked {verb.lower()}.",
        entity_type=NotificationEntityType.WORK_ORDER,
        entity_id=work_order_id,
        equipment_id=equipment_id,
        dedupe_key=f"wo_term:{work_order_id}:{new_status.value}",
        clock=clock,
    )


async def sync_pm_due_notifications(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    org_timezone: str,
    clock: Clock,
) -> None:
    """Idempotently materialize daily PM due reminders without spamming duplicate rows."""
    today = org_today(clock, org_timezone)
    tomorrow = today + timedelta(days=1)

    rows = (
        await session.execute(
            select(
                PreventiveMaintenanceSchedule.id,
                PreventiveMaintenanceSchedule.equipment_id,
                PreventiveMaintenanceSchedule.engineer_id,
                PreventiveMaintenanceSchedule.due_date,
                Equipment.equipment_code,
            )
            .join(
                Equipment,
                (Equipment.id == PreventiveMaintenanceSchedule.equipment_id)
                & (Equipment.organization_id == PreventiveMaintenanceSchedule.organization_id),
            )
            .where(
                PreventiveMaintenanceSchedule.organization_id == organization_id,
                PreventiveMaintenanceSchedule.completed_at.is_(None),
                PreventiveMaintenanceSchedule.due_date <= tomorrow,
            )
        )
    ).all()

    if not rows:
        return

    managers = await _active_user_ids_by_roles(
        session,
        organization_id=organization_id,
        roles=(MemberRole.MANAGER,),
    )

    for sched_id, eq_id, eng_id, due_date, eq_code in rows:
        if due_date < today:
            days_past = (today - due_date).days
            status_tag = "past_due"
            severity = NotificationSeverity.CRITICAL
            title = f"{eq_code} — Inspection Past Due"
            body = f"Scheduled inspection is past due by {days_past} day(s)."
            recipients = [eng_id, *managers]
        elif due_date == today:
            status_tag = "due_today"
            severity = NotificationSeverity.WARNING
            title = f"{eq_code} — Inspection Due Today"
            body = "Scheduled preventive maintenance inspection is due today."
            recipients = [eng_id]
        else:
            status_tag = "due_soon"
            severity = NotificationSeverity.INFO
            title = f"{eq_code} — Inspection Due Soon"
            body = "Scheduled preventive maintenance inspection is due tomorrow."
            recipients = [eng_id]

        await _insert_deduped(
            session,
            organization_id=organization_id,
            recipient_user_ids=recipients,
            category=NotificationCategory.MAINTENANCE,
            severity=severity,
            title=title,
            body=body,
            entity_type=NotificationEntityType.MAINTENANCE,
            entity_id=sched_id,
            equipment_id=eq_id,
            dedupe_key=f"pm:{sched_id}:{status_tag}:{today.isoformat()}",
            clock=clock,
        )


async def _get_counters(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    user_id: uuid.UUID,
) -> tuple[int, int, int]:
    unread = int(
        (
            await session.execute(
                select(func.count(Notification.id)).where(
                    Notification.organization_id == organization_id,
                    Notification.recipient_user_id == user_id,
                    Notification.read_at.is_(None),
                )
            )
        ).scalar_one()
    )
    critical = int(
        (
            await session.execute(
                select(func.count(Notification.id)).where(
                    Notification.organization_id == organization_id,
                    Notification.recipient_user_id == user_id,
                    Notification.read_at.is_(None),
                    Notification.category == NotificationCategory.CRITICAL.value,
                )
            )
        ).scalar_one()
    )
    pending_approvals = int(
        (
            await session.execute(
                select(func.count(WorkOrder.id)).where(
                    WorkOrder.organization_id == organization_id,
                    WorkOrder.status == WorkOrderStatus.PENDING_APPROVAL.value,
                )
            )
        ).scalar_one()
    )
    return unread, critical, pending_approvals


async def list_notifications(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    category: NotificationFilterCategory,
    unread_only: bool,
    limit: int,
    clock: Clock,
) -> NotificationPopoverResponse:
    """Sync daily PM reminders idempotently and return bell-popover payload."""
    await sync_pm_due_notifications(
        session,
        organization_id=tenant.organization_id,
        org_timezone=tenant.timezone,
        clock=clock,
    )
    await session.flush()

    unread, critical, pending_approvals = await _get_counters(
        session,
        organization_id=tenant.organization_id,
        user_id=tenant.user.id,
    )

    filters: list[Any] = [
        Notification.organization_id == tenant.organization_id,
        Notification.recipient_user_id == tenant.user.id,
    ]
    if unread_only or category == "unread":
        filters.append(Notification.read_at.is_(None))
    elif category != "all":
        filters.append(Notification.category == category)

    rows = list(
        (
            await session.execute(
                select(Notification)
                .where(*filters)
                .order_by(Notification.created_at.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    response = NotificationPopoverResponse(
        unread_count=unread,
        critical_count=critical,
        pending_approvals_count=pending_approvals,
        items=[
            NotificationItem(
                id=n.id,
                category=NotificationCategory(n.category),
                severity=NotificationSeverity(n.severity),
                title=n.title,
                body=n.body,
                entity_type=NotificationEntityType(n.entity_type),
                entity_id=n.entity_id,
                equipment_id=n.equipment_id,
                read_at=n.read_at,
                created_at=n.created_at,
            )
            for n in rows
        ],
    )
    await session.commit()
    return response


async def get_unread_counts(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    clock: Clock,
) -> UnreadCountResponse:
    await sync_pm_due_notifications(
        session,
        organization_id=tenant.organization_id,
        org_timezone=tenant.timezone,
        clock=clock,
    )
    await session.flush()
    unread, critical, pending_approvals = await _get_counters(
        session,
        organization_id=tenant.organization_id,
        user_id=tenant.user.id,
    )
    await session.commit()
    return UnreadCountResponse(
        unread_count=unread,
        critical_count=critical,
        pending_approvals_count=pending_approvals,
    )


async def mark_read(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    notification_id: uuid.UUID,
    clock: Clock,
) -> NotificationItem:
    notif = (
        await session.execute(
            select(Notification).where(
                Notification.organization_id == tenant.organization_id,
                Notification.recipient_user_id == tenant.user.id,
                Notification.id == notification_id,
            )
        )
    ).scalar_one_or_none()
    if notif is None:
        raise AppError(code=ErrorCode.NOT_FOUND, message="Notification not found")

    if notif.read_at is None:
        notif.read_at = clock.now_utc()
        await session.flush()
        await session.refresh(notif)
        item = NotificationItem(
            id=notif.id,
            category=NotificationCategory(notif.category),
            severity=NotificationSeverity(notif.severity),
            title=notif.title,
            body=notif.body,
            entity_type=NotificationEntityType(notif.entity_type),
            entity_id=notif.entity_id,
            equipment_id=notif.equipment_id,
            read_at=notif.read_at,
            created_at=notif.created_at,
        )
        await session.commit()
        return item

    return NotificationItem(
        id=notif.id,
        category=NotificationCategory(notif.category),
        severity=NotificationSeverity(notif.severity),
        title=notif.title,
        body=notif.body,
        entity_type=NotificationEntityType(notif.entity_type),
        entity_id=notif.entity_id,
        equipment_id=notif.equipment_id,
        read_at=notif.read_at,
        created_at=notif.created_at,
    )


async def mark_all_read(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    clock: Clock,
) -> MarkAllReadResponse:
    result = await session.execute(
        update(Notification)
        .where(
            Notification.organization_id == tenant.organization_id,
            Notification.recipient_user_id == tenant.user.id,
            Notification.read_at.is_(None),
        )
        .values(read_at=clock.now_utc())
    )
    await session.commit()
    return MarkAllReadResponse(updated_count=int(getattr(result, "rowcount", 0) or 0))
