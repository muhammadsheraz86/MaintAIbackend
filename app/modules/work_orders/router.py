"""Work Orders routes (/api/v1/work-orders)."""

from __future__ import annotations

import uuid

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
from app.models.domain import WorkOrderPriority, WorkOrderStatus
from app.modules.work_orders import service
from app.modules.work_orders.schemas import (
    WOApproveAssignRequest,
    WOCancelRequest,
    WOCreateRequest,
    WorkOrderListResponse,
    WorkOrderResponse,
    WOTransitionRequest,
    WOUpdateRequest,
)

router = APIRouter(prefix="/work-orders", tags=["work-orders"])


@router.get(
    "",
    response_model=WorkOrderListResponse,
    operation_id="work_orders_list",
    summary="List work orders with filters, pagination, and 6 status KPI counts",
)
async def work_orders_list_endpoint(
    equipment_id: uuid.UUID | None = Query(default=None),
    priority: WorkOrderPriority | None = Query(default=None),
    wo_status: WorkOrderStatus | None = Query(default=None, alias="status"),
    open_only: bool = Query(default=False),
    assignee_id: uuid.UUID | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
) -> WorkOrderListResponse:
    return await service.list_work_orders(
        session,
        tenant=tenant,
        equipment_id=equipment_id,
        priority=priority,
        status=wo_status,
        open_only=open_only,
        assignee_id=assignee_id,
        q=q,
        limit=limit,
        offset=offset,
    )


@router.post(
    "",
    response_model=WorkOrderResponse,
    status_code=status.HTTP_201_CREATED,
    operation_id="work_orders_create",
    summary="Create a three-field work order with atomic WO-xxx sequence (ENGINEER only)",
)
async def work_orders_create_endpoint(
    payload: WOCreateRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> WorkOrderResponse:
    await enforce_rate_limit(
        limiter,
        key=f"wo_create:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_default_max,
        window_seconds=settings.rate_limit_default_window_seconds,
    )
    result, replayed = await service.create_work_order(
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


@router.get(
    "/{work_order_id}",
    response_model=WorkOrderResponse,
    operation_id="work_orders_get",
    summary="Get a work order with full status event history (404 across tenants)",
)
async def work_orders_get_endpoint(
    work_order_id: uuid.UUID,
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
) -> WorkOrderResponse:
    return await service.get_work_order(session, tenant=tenant, work_order_id=work_order_id)


@router.post(
    "/{work_order_id}/approve-assign",
    response_model=WorkOrderResponse,
    operation_id="work_orders_approve_assign",
    summary="Approve & assign a pending work order to an active ENGINEER (MANAGER only)",
)
async def work_orders_approve_assign_endpoint(
    work_order_id: uuid.UUID,
    payload: WOApproveAssignRequest,
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> WorkOrderResponse:
    await enforce_rate_limit(
        limiter,
        key=f"wo_approve:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_default_max,
        window_seconds=settings.rate_limit_default_window_seconds,
    )
    return await service.approve_and_assign(
        session,
        tenant=tenant,
        work_order_id=work_order_id,
        payload=payload,
        clock=clock,
    )


@router.post(
    "/{work_order_id}/transition",
    response_model=WorkOrderResponse,
    operation_id="work_orders_transition",
    summary="Progress assigned work order (start, wait_for_parts, resume, complete)",
)
async def work_orders_transition_endpoint(
    work_order_id: uuid.UUID,
    payload: WOTransitionRequest,
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> WorkOrderResponse:
    await enforce_rate_limit(
        limiter,
        key=f"wo_transition:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_default_max,
        window_seconds=settings.rate_limit_default_window_seconds,
    )
    return await service.transition_work_order(
        session,
        tenant=tenant,
        work_order_id=work_order_id,
        payload=payload,
        clock=clock,
    )


@router.patch(
    "/{work_order_id}",
    response_model=WorkOrderResponse,
    operation_id="work_orders_update",
    summary="Edit issue/priority ONLY while IN_PROGRESS (assigned ENGINEER only)",
)
async def work_orders_update_endpoint(
    work_order_id: uuid.UUID,
    payload: WOUpdateRequest,
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> WorkOrderResponse:
    await enforce_rate_limit(
        limiter,
        key=f"wo_edit:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_default_max,
        window_seconds=settings.rate_limit_default_window_seconds,
    )
    return await service.update_work_order(
        session,
        tenant=tenant,
        work_order_id=work_order_id,
        payload=payload,
        clock=clock,
    )


@router.post(
    "/{work_order_id}/cancel",
    response_model=WorkOrderResponse,
    operation_id="work_orders_cancel",
    summary="Cancel a non-terminal work order preserving its number (MANAGER only)",
)
async def work_orders_cancel_endpoint(
    work_order_id: uuid.UUID,
    payload: WOCancelRequest,
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> WorkOrderResponse:
    await enforce_rate_limit(
        limiter,
        key=f"wo_cancel:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_default_max,
        window_seconds=settings.rate_limit_default_window_seconds,
    )
    return await service.cancel_work_order(
        session,
        tenant=tenant,
        work_order_id=work_order_id,
        payload=payload,
        clock=clock,
    )
