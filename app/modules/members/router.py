"""Organization members, invites, role change, revoke, and access activity routes."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Header, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import ClerkIdentityClient
from app.core.clock import Clock
from app.core.config import Settings
from app.core.idempotency import normalize_idempotency_key
from app.core.rate_limit import RateLimiter, enforce_rate_limit
from app.core.tenancy import (
    TenantContext,
    get_app_settings,
    get_clerk_client,
    get_clock,
    get_db_session,
    get_rate_limiter,
    get_tenant_context,
)
from app.models.core import MemberRole, MemberStatus
from app.modules.members import service
from app.modules.members.schemas import (
    ActivityLogListResponse,
    ChangeMemberRoleRequest,
    InviteMemberRequest,
    InviteMemberResponse,
    MemberListResponse,
    MemberSummary,
)

router = APIRouter(prefix="/members", tags=["members"])


@router.get(
    "",
    response_model=MemberListResponse,
    operation_id="members_list",
    summary="List organization members with optional role, status, and search filters",
)
async def members_list_endpoint(
    role: MemberRole | None = Query(default=None),
    member_status: MemberStatus | None = Query(default=None, alias="status"),
    q: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
) -> MemberListResponse:
    return await service.list_members(
        session,
        tenant=tenant,
        role=role,
        status=member_status,
        q=q,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/invite",
    response_model=InviteMemberResponse,
    status_code=status.HTTP_201_CREATED,
    operation_id="members_invite",
    summary="Invite a new member with an explicit role (ADMIN only)",
)
async def members_invite_endpoint(
    payload: InviteMemberRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    clerk_client: ClerkIdentityClient = Depends(get_clerk_client),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> InviteMemberResponse:
    await enforce_rate_limit(
        limiter,
        key=f"invite:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_default_max,
        window_seconds=settings.rate_limit_default_window_seconds,
    )
    result, replayed = await service.invite_member(
        session,
        tenant=tenant,
        payload=payload,
        clerk_client=clerk_client,
        settings=settings,
        clock=clock,
        idempotency_key=normalize_idempotency_key(idempotency_key),
    )
    if replayed:
        response.status_code = status.HTTP_200_OK
    return result


@router.patch(
    "/{member_id}/role",
    response_model=MemberSummary,
    operation_id="members_change_role",
    summary="Change a member's role with last-admin and active-work safeguards (ADMIN only)",
)
async def members_change_role_endpoint(
    member_id: uuid.UUID,
    payload: ChangeMemberRoleRequest,
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> MemberSummary:
    await enforce_rate_limit(
        limiter,
        key=f"member_role:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_default_max,
        window_seconds=settings.rate_limit_default_window_seconds,
    )
    return await service.change_member_role(
        session,
        tenant=tenant,
        member_id=member_id,
        payload=payload,
        clock=clock,
    )


@router.post(
    "/{member_id}/revoke",
    response_model=MemberSummary,
    operation_id="members_revoke",
    summary="Revoke a member's access immediately with safeguards (ADMIN only)",
)
async def members_revoke_endpoint(
    member_id: uuid.UUID,
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> MemberSummary:
    await enforce_rate_limit(
        limiter,
        key=f"member_revoke:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_default_max,
        window_seconds=settings.rate_limit_default_window_seconds,
    )
    return await service.revoke_member(
        session,
        tenant=tenant,
        member_id=member_id,
        clock=clock,
    )


@router.get(
    "/activity",
    response_model=ActivityLogListResponse,
    operation_id="members_activity_list",
    summary="List organization access and membership audit logs (ADMIN only)",
)
async def members_activity_list_endpoint(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
) -> ActivityLogListResponse:
    return await service.list_access_activity(
        session,
        tenant=tenant,
        limit=limit,
        offset=offset,
    )
