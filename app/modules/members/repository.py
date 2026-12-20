"""SQLAlchemy repository for members, invitations, safeguard checks, and access logs."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import escape_like
from app.models.core import (
    ActivityLog,
    InviteStatus,
    MemberRole,
    MemberStatus,
    OrganizationInvite,
    OrganizationMember,
    User,
)
from app.models.domain import PreventiveMaintenanceSchedule, WorkOrder, WorkOrderStatus
from app.modules.members.schemas import ActivityLogItem, MemberSummary

_TERMINAL_WO_STATUSES = (WorkOrderStatus.COMPLETED.value, WorkOrderStatus.CANCELLED.value)
_ACCESS_ENTITY_TYPES = ("organization", "member", "invite")


async def list_members(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    role: MemberRole | None,
    status: MemberStatus | None,
    q: str | None,
    limit: int,
    offset: int,
) -> tuple[list[MemberSummary], int]:
    base_filters = [OrganizationMember.organization_id == organization_id]
    if role is not None:
        base_filters.append(OrganizationMember.role == role.value)
    if status is not None:
        base_filters.append(OrganizationMember.status == status.value)
    if q and q.strip():
        pattern = f"%{escape_like(q.strip())}%"
        base_filters.append(
            or_(
                User.full_name.ilike(pattern, escape="\\"),
                User.email.ilike(pattern, escape="\\"),
            )
        )

    count_stmt = (
        select(func.count(OrganizationMember.id))
        .join(User, User.id == OrganizationMember.user_id)
        .where(*base_filters)
    )
    total = int((await session.execute(count_stmt)).scalar_one())

    rows_stmt = (
        select(OrganizationMember, User)
        .join(User, User.id == OrganizationMember.user_id)
        .where(*base_filters)
        .order_by(OrganizationMember.created_at.asc())
        .limit(limit)
        .offset(offset)
    )
    rows = (await session.execute(rows_stmt)).all()
    items = [
        MemberSummary(
            id=member.id,
            user_id=user.id,
            email=user.email,
            full_name=user.full_name,
            designation=user.designation,
            role=MemberRole(member.role),
            status=MemberStatus(member.status),
            invited_at=member.invited_at,
            revoked_at=member.revoked_at,
            created_at=member.created_at,
        )
        for member, user in rows
    ]
    return items, total


async def get_member_with_user(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    member_id: uuid.UUID,
    for_update: bool = False,
) -> tuple[OrganizationMember, User] | None:
    stmt = (
        select(OrganizationMember, User)
        .join(User, User.id == OrganizationMember.user_id)
        .where(
            OrganizationMember.organization_id == organization_id,
            OrganizationMember.id == member_id,
        )
    )
    if for_update:
        stmt = stmt.with_for_update(of=OrganizationMember)
    row = (await session.execute(stmt)).first()
    if row is None:
        return None
    return row[0], row[1]


async def find_member_by_email(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    email: str,
) -> OrganizationMember | None:
    stmt = (
        select(OrganizationMember)
        .join(User, User.id == OrganizationMember.user_id)
        .where(
            OrganizationMember.organization_id == organization_id,
            func.lower(User.email) == email.strip().lower(),
        )
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def find_active_member_by_email(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    email: str,
) -> OrganizationMember | None:
    stmt = (
        select(OrganizationMember)
        .join(User, User.id == OrganizationMember.user_id)
        .where(
            OrganizationMember.organization_id == organization_id,
            func.lower(User.email) == email.strip().lower(),
            OrganizationMember.status == MemberStatus.ACTIVE.value,
        )
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def count_active_admins(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
) -> int:
    stmt = select(func.count(OrganizationMember.id)).where(
        OrganizationMember.organization_id == organization_id,
        OrganizationMember.role == MemberRole.ADMIN.value,
        OrganizationMember.status == MemberStatus.ACTIVE.value,
    )
    return int((await session.execute(stmt)).scalar_one())


async def get_incomplete_pm_ids(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    user_id: uuid.UUID,
) -> list[uuid.UUID]:
    stmt = select(PreventiveMaintenanceSchedule.id).where(
        PreventiveMaintenanceSchedule.organization_id == organization_id,
        PreventiveMaintenanceSchedule.engineer_id == user_id,
        PreventiveMaintenanceSchedule.completed_at.is_(None),
    )
    return list((await session.execute(stmt)).scalars().all())


async def get_non_terminal_wo_ids(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    user_id: uuid.UUID,
) -> list[uuid.UUID]:
    stmt = select(WorkOrder.id).where(
        WorkOrder.organization_id == organization_id,
        WorkOrder.assignee_id == user_id,
        WorkOrder.status.notin_(_TERMINAL_WO_STATUSES),
    )
    return list((await session.execute(stmt)).scalars().all())


async def revoke_pending_invites_for_email(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    email: str,
) -> None:
    stmt = (
        update(OrganizationInvite)
        .where(
            OrganizationInvite.organization_id == organization_id,
            func.lower(OrganizationInvite.email) == email.strip().lower(),
            OrganizationInvite.status == InviteStatus.PENDING.value,
        )
        .values(status=InviteStatus.REVOKED.value)
    )
    await session.execute(stmt)


async def create_invite(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    email: str,
    full_name: str,
    role: MemberRole,
    token_hash: str,
    clerk_invitation_id: str | None,
    invited_by: uuid.UUID,
    expires_at: datetime,
    now: datetime,
) -> OrganizationInvite:
    invite = OrganizationInvite(
        organization_id=organization_id,
        email=email.strip().lower(),
        full_name=full_name.strip(),
        role=role.value,
        token_hash=token_hash,
        clerk_invitation_id=clerk_invitation_id,
        status=InviteStatus.PENDING.value,
        invited_by=invited_by,
        expires_at=expires_at,
        created_at=now,
    )
    session.add(invite)
    await session.flush()
    return invite


async def append_activity_log(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    actor_id: uuid.UUID | None,
    entity_type: str,
    entity_id: uuid.UUID,
    action: str,
    previous_state: str | None,
    new_state: str | None,
    metadata: dict[str, Any],
    occurred_at: datetime,
) -> ActivityLog:
    entry = ActivityLog(
        organization_id=organization_id,
        actor_id=actor_id,
        entity_type=entity_type,
        entity_id=entity_id,
        action=action,
        previous_state=previous_state,
        new_state=new_state,
        metadata_json=metadata,
        occurred_at=occurred_at,
    )
    session.add(entry)
    await session.flush()
    return entry


async def list_access_activity(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    limit: int,
    offset: int,
) -> tuple[list[ActivityLogItem], int]:
    filters = (
        ActivityLog.organization_id == organization_id,
        ActivityLog.entity_type.in_(_ACCESS_ENTITY_TYPES),
    )
    count_stmt = select(func.count(ActivityLog.id)).where(*filters)
    total = int((await session.execute(count_stmt)).scalar_one())

    rows_stmt = (
        select(ActivityLog, User.full_name)
        .outerjoin(User, User.id == ActivityLog.actor_id)
        .where(*filters)
        .order_by(ActivityLog.occurred_at.desc())
        .limit(limit)
        .offset(offset)
    )
    rows = (await session.execute(rows_stmt)).all()
    items = [
        ActivityLogItem(
            id=log.id,
            actor_id=log.actor_id,
            actor_name=actor_name,
            entity_type=log.entity_type,
            entity_id=log.entity_id,
            action=log.action,
            previous_state=log.previous_state,
            new_state=log.new_state,
            metadata=dict(log.metadata_json or {}),
            occurred_at=log.occurred_at,
        )
        for log, actor_name in rows
    ]
    return items, total
