"""Preventive Maintenance routes (/api/v1/maintenance)."""

from __future__ import annotations

import uuid
from datetime import date

from fastapi import APIRouter, Depends, Header, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.config import Settings
from app.core.idempotency import normalize_idempotency_key
from app.core.rate_limit import RateLimiter, enforce_rate_limit
from app.core.tenancy import (
    TenantContext,
    get_app_settings,
    get_clock,
    get_db_session,
    get_rate_limiter,
    get_tenant_context,
)
from app.models.domain import Department
from app.modules.maintenance import service
from app.modules.maintenance.policies import PMDerivedStatus
from app.modules.maintenance.schemas import PMCreateRequest, PMListResponse, PMScheduleResponse

router = APIRouter(prefix="/maintenance", tags=["maintenance"])


@router.get(
    "",
    response_model=PMListResponse,
    operation_id="maintenance_list",
    summary="List/calendar PM schedules with SQL timezone-derived statuses & 4 KPI counts",
)
async def maintenance_list_endpoint(
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
    equipment_id: uuid.UUID | None = Query(default=None),
    department: Department | None = Query(default=None),
    pm_status: PMDerivedStatus | None = Query(default=None, alias="status"),
    q: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    clock: Clock = Depends(get_clock),
) -> PMListResponse:
    return await service.list_schedules(
        session,
        tenant=tenant,
        clock=clock,
        from_date=from_date,
        to_date=to_date,
        equipment_id=equipment_id,
        department=department,
        status=pm_status,
        q=q,
        limit=limit,
        offset=offset,
    )


@router.post(
    "",
    response_model=PMScheduleResponse,
    status_code=status.HTTP_201_CREATED,
    operation_id="maintenance_create",
    summary="Schedule a two-field PM inspection (ENGINEER only; auto-assigned to caller)",
)
async def maintenance_create_endpoint(
    payload: PMCreateRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> PMScheduleResponse:
    await enforce_rate_limit(
        limiter,
        key=f"pm_create:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_default_max,
        window_seconds=settings.rate_limit_default_window_seconds,
    )
    result, replayed = await service.create_schedule(
        session,
        tenant=tenant,
        payload=payload,
        settings=settings,
        clock=clock,
        idempotency_key=normalize_idempotency_key(idempotency_key),
    )
    if replayed:
        response.status_code = status.HTTP_200_OK
    return result


@router.post(
    "/{schedule_id}/complete",
    response_model=PMScheduleResponse,
    operation_id="maintenance_complete",
    summary="Mark an incomplete PM inspection complete (owning ENGINEER only, once)",
)
async def maintenance_complete_endpoint(
    schedule_id: uuid.UUID,
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> PMScheduleResponse:
    await enforce_rate_limit(
        limiter,
        key=f"pm_complete:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_default_max,
        window_seconds=settings.rate_limit_default_window_seconds,
    )
    return await service.complete_schedule(
        session,
        tenant=tenant,
        schedule_id=schedule_id,
        clock=clock,
    )
