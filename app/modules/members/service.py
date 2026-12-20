"""Service logic for organization members, invitations, role changes, and revocation."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import ClerkIdentityClient
from app.core.clock import Clock
from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.core.idempotency import (
    check_idempotency,
    hash_request_payload,
    save_idempotency,
)
from app.core.tenancy import TenantContext
from app.models.core import InviteStatus, MemberRole, MemberStatus
from app.modules.members import policies, repository
from app.modules.members.schemas import (
    ActivityLogListResponse,
    ChangeMemberRoleRequest,
    InviteMemberRequest,
    InviteMemberResponse,
    MemberListResponse,
    MemberSummary,
)

_INVITE_TTL_DAYS = 7


async def list_members(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    role: MemberRole | None,
    status: MemberStatus | None,
    q: str | None,
    limit: int,
    offset: int,
) -> MemberListResponse:
    items, total = await repository.list_members(
        session,
        organization_id=tenant.organization_id,
        role=role,
        status=status,
        q=q,
        limit=limit,
        offset=offset,
    )
    return MemberListResponse(items=items, total=total, limit=limit, offset=offset)


async def invite_member(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    payload: InviteMemberRequest,
    clerk_client: ClerkIdentityClient,
    settings: Settings,
    clock: Clock,
    idempotency_key: str | None,
) -> tuple[InviteMemberResponse, bool]:
    """Create invitation, send via Clerk, write audit log, handle idempotency."""
    policies.require_admin(tenant.role)

    route_key = "POST /api/v1/members/invite"
    req_hash = hash_request_payload(payload.model_dump(mode="json"))
    replay = await check_idempotency(
        session,
        organization_id=tenant.organization_id,
        user_id=tenant.user.id,
        route=route_key,
        key=idempotency_key,
        request_hash=req_hash,
        clock=clock,
    )
    if replay is not None:
        return InviteMemberResponse.model_validate(replay.response_body), True

    normalized_email = str(payload.email).strip().lower()
    existing_member = await repository.find_member_by_email(
        session,
        organization_id=tenant.organization_id,
        email=normalized_email,
    )
    if existing_member is not None:
        if existing_member.status == MemberStatus.REVOKED.value:
            raise AppError(
                code=ErrorCode.CONFLICT,
                message=(
                    "A member with this email was previously revoked from this organization "
                    "and cannot be re-invited via pending invite claim"
                ),
            )
        raise AppError(
            code=ErrorCode.CONFLICT,
            message="A user with this email is already an active member of this organization",
        )

    await repository.revoke_pending_invites_for_email(
        session,
        organization_id=tenant.organization_id,
        email=normalized_email,
    )

    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    now = clock.now_utc()
    expires_at = now + timedelta(days=_INVITE_TTL_DAYS)

    redirect_url = f"{settings.frontend_url.rstrip('/')}/accept-invite"
    clerk_result = await clerk_client.create_invitation(
        email=normalized_email,
        redirect_url=redirect_url,
        public_metadata={
            "organization_id": str(tenant.organization_id),
            "role": payload.role.value,
        },
    )

    invite = await repository.create_invite(
        session,
        organization_id=tenant.organization_id,
        email=normalized_email,
        full_name=payload.full_name,
        role=payload.role,
        token_hash=token_hash,
        clerk_invitation_id=clerk_result.invitation_id or None,
        invited_by=tenant.user.id,
        expires_at=expires_at,
        now=now,
    )

    await repository.append_activity_log(
        session,
        organization_id=tenant.organization_id,
        actor_id=tenant.user.id,
        entity_type="invite",
        entity_id=invite.id,
        action="member_invited",
        previous_state=None,
        new_state=InviteStatus.PENDING.value,
        metadata={"email": normalized_email, "role": payload.role.value},
        occurred_at=now,
    )

    response = InviteMemberResponse(
        id=invite.id,
        organization_id=invite.organization_id,
        full_name=invite.full_name,
        email=invite.email,
        role=MemberRole(invite.role),
        status=InviteStatus(invite.status),
        clerk_invitation_id=invite.clerk_invitation_id,
        expires_at=invite.expires_at,
        created_at=invite.created_at,
    )
    await save_idempotency(
        session,
        organization_id=tenant.organization_id,
        user_id=tenant.user.id,
        route=route_key,
        key=idempotency_key,
        request_hash=req_hash,
        status_code=201,
        response_body=response.model_dump(mode="json"),
        clock=clock,
        ttl_hours=settings.idempotency_ttl_hours,
    )
    await session.commit()
    return response, False


async def change_member_role(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    member_id: uuid.UUID,
    payload: ChangeMemberRoleRequest,
    clock: Clock,
) -> MemberSummary:
    """Change member role after enforcing last-admin and active-work safeguards."""
    policies.require_admin(tenant.role)

    found = await repository.get_member_with_user(
        session,
        organization_id=tenant.organization_id,
        member_id=member_id,
        for_update=True,
    )
    if found is None:
        raise AppError(code=ErrorCode.NOT_FOUND, message="Member not found")

    member, user = found
    current_role = MemberRole(member.role)
    current_status = MemberStatus(member.status)

    if current_status != MemberStatus.ACTIVE:
        raise AppError(
            code=ErrorCode.CONFLICT,
            message="Cannot change role of a revoked member",
        )
    if current_role == payload.role:
        return MemberSummary(
            id=member.id,
            user_id=user.id,
            email=user.email,
            full_name=user.full_name,
            designation=user.designation,
            role=current_role,
            status=current_status,
            invited_at=member.invited_at,
            revoked_at=member.revoked_at,
            created_at=member.created_at,
        )

    active_admin_count = await repository.count_active_admins(
        session, organization_id=tenant.organization_id
    )
    policies.check_last_admin_safeguard(
        active_admin_count=active_admin_count,
        target_role=current_role,
        target_status=current_status,
        new_role=payload.role,
    )

    if current_role == MemberRole.ENGINEER and payload.role != MemberRole.ENGINEER:
        incomplete_pm_ids = await repository.get_incomplete_pm_ids(
            session, organization_id=tenant.organization_id, user_id=user.id
        )
        non_terminal_wo_ids = await repository.get_non_terminal_wo_ids(
            session, organization_id=tenant.organization_id, user_id=user.id
        )
        policies.check_active_work_safeguard(
            target_role=current_role,
            new_role=payload.role,
            revoking=False,
            incomplete_pm_ids=incomplete_pm_ids,
            non_terminal_wo_ids=non_terminal_wo_ids,
        )

    now = clock.now_utc()
    member.role = payload.role.value
    member.updated_at = now
    await session.flush()

    await repository.append_activity_log(
        session,
        organization_id=tenant.organization_id,
        actor_id=tenant.user.id,
        entity_type="member",
        entity_id=member.id,
        action="member_role_changed",
        previous_state=current_role.value,
        new_state=payload.role.value,
        metadata={"target_user_id": str(user.id)},
        occurred_at=now,
    )
    await session.commit()

    return MemberSummary(
        id=member.id,
        user_id=user.id,
        email=user.email,
        full_name=user.full_name,
        designation=user.designation,
        role=payload.role,
        status=current_status,
        invited_at=member.invited_at,
        revoked_at=member.revoked_at,
        created_at=member.created_at,
    )


async def revoke_member(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    member_id: uuid.UUID,
    clock: Clock,
) -> MemberSummary:
    """Revoke member access immediately after enforcing safeguards."""
    policies.require_admin(tenant.role)

    found = await repository.get_member_with_user(
        session,
        organization_id=tenant.organization_id,
        member_id=member_id,
        for_update=True,
    )
    if found is None:
        raise AppError(code=ErrorCode.NOT_FOUND, message="Member not found")

    member, user = found
    current_role = MemberRole(member.role)
    current_status = MemberStatus(member.status)

    if current_status == MemberStatus.REVOKED:
        raise AppError(code=ErrorCode.CONFLICT, message="Member access is already revoked")

    active_admin_count = await repository.count_active_admins(
        session, organization_id=tenant.organization_id
    )
    policies.check_last_admin_safeguard(
        active_admin_count=active_admin_count,
        target_role=current_role,
        target_status=current_status,
        revoking=True,
    )

    incomplete_pm_ids = await repository.get_incomplete_pm_ids(
        session, organization_id=tenant.organization_id, user_id=user.id
    )
    non_terminal_wo_ids = await repository.get_non_terminal_wo_ids(
        session, organization_id=tenant.organization_id, user_id=user.id
    )
    policies.check_active_work_safeguard(
        target_role=current_role,
        new_role=None,
        revoking=True,
        incomplete_pm_ids=incomplete_pm_ids,
        non_terminal_wo_ids=non_terminal_wo_ids,
    )

    now = clock.now_utc()
    member.status = MemberStatus.REVOKED.value
    member.revoked_by = tenant.user.id
    member.revoked_at = now
    member.updated_at = now
    await session.flush()

    await repository.append_activity_log(
        session,
        organization_id=tenant.organization_id,
        actor_id=tenant.user.id,
        entity_type="member",
        entity_id=member.id,
        action="member_revoked",
        previous_state=MemberStatus.ACTIVE.value,
        new_state=MemberStatus.REVOKED.value,
        metadata={"target_user_id": str(user.id), "previous_role": current_role.value},
        occurred_at=now,
    )
    await session.commit()

    return MemberSummary(
        id=member.id,
        user_id=user.id,
        email=user.email,
        full_name=user.full_name,
        designation=user.designation,
        role=current_role,
        status=MemberStatus.REVOKED,
        invited_at=member.invited_at,
        revoked_at=member.revoked_at,
        created_at=member.created_at,
    )


async def list_access_activity(
    session: AsyncSession,
    *,
    tenant: TenantContext,
    limit: int,
    offset: int,
) -> ActivityLogListResponse:
    """List organization access & membership audit logs (ADMIN only)."""
    policies.require_admin(tenant.role)
    items, total = await repository.list_access_activity(
        session,
        organization_id=tenant.organization_id,
        limit=limit,
        offset=offset,
    )
    return ActivityLogListResponse(items=items, total=total, limit=limit, offset=offset)
