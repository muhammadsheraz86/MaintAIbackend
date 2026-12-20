"""Top-bar bell-popover notifications routes (/api/v1/notifications)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.config import Settings
from app.core.rate_limit import RateLimiter, enforce_rate_limit
from app.core.tenancy import (
    TenantContext,
    get_app_settings,
    get_clock,
    get_db_session,
    get_rate_limiter,
    get_tenant_context,
)
from app.modules.notifications import service
from app.modules.notifications.schemas import (
    MarkAllReadResponse,
    NotificationFilterCategory,
    NotificationItem,
    NotificationPopoverResponse,
    UnreadCountResponse,
)

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get(
    "",
    response_model=NotificationPopoverResponse,
    operation_id="notifications_list",
    summary="Top-bar bell popover payload with summary counters and deep-links",
)
async def notifications_list_endpoint(
    category: NotificationFilterCategory = Query(default="all"),
    unread_only: bool = Query(default=False),
    limit: int = Query(default=20, ge=1, le=50),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    clock: Clock = Depends(get_clock),
) -> NotificationPopoverResponse:
    return await service.list_notifications(
        session,
        tenant=tenant,
        category=category,
        unread_only=unread_only,
        limit=limit,
        clock=clock,
    )


@router.get(
    "/unread-count",
    response_model=UnreadCountResponse,
    operation_id="notifications_unread_count",
    summary="Unread notification badge count (no rate limit)",
)
async def notifications_unread_count_endpoint(
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    clock: Clock = Depends(get_clock),
) -> UnreadCountResponse:
    return await service.get_unread_counts(session, tenant=tenant, clock=clock)


@router.patch(
    "/{notification_id}/read",
    response_model=NotificationItem,
    operation_id="notifications_mark_read",
    summary="Mark one notification as read (recipient only; 404 for foreign ID)",
)
async def notifications_mark_read_endpoint(
    notification_id: uuid.UUID,
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> NotificationItem:
    await enforce_rate_limit(
        limiter,
        key=f"notif_read:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_default_max,
        window_seconds=settings.rate_limit_default_window_seconds,
    )
    return await service.mark_read(
        session,
        tenant=tenant,
        notification_id=notification_id,
        clock=clock,
    )


@router.post(
    "/read-all",
    response_model=MarkAllReadResponse,
    operation_id="notifications_mark_all_read",
    summary="Mark all unread notifications for the caller in this org as read",
)
async def notifications_mark_all_read_endpoint(
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> MarkAllReadResponse:
    await enforce_rate_limit(
        limiter,
        key=f"notif_read:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_default_max,
        window_seconds=settings.rate_limit_default_window_seconds,
    )
    return await service.mark_all_read(session, tenant=tenant, clock=clock)
