"""Dashboard routes (/api/v1/dashboard)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.tenancy import TenantContext, get_clock, get_db_session, get_tenant_context
from app.modules.dashboard import service
from app.modules.dashboard.schemas import DashboardAlertsResponse, DashboardResponse

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


@router.get(
    "",
    response_model=DashboardResponse,
    operation_id="dashboard_get",
    summary="Single aggregate dashboard payload reusing shared module SQL predicates",
)
async def dashboard_get_endpoint(
    trend_days: int = Query(default=7, ge=7, le=90),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    clock: Clock = Depends(get_clock),
) -> DashboardResponse:
    return await service.get_dashboard(
        session,
        tenant=tenant,
        clock=clock,
        trend_days=trend_days,
    )


@router.get(
    "/alerts",
    response_model=DashboardAlertsResponse,
    operation_id="dashboard_alerts_get",
    summary="Dynamically derived dashboard alerts (critical faults, PM due, pending WO approvals)",
)
async def dashboard_alerts_endpoint(
    limit: int = Query(default=20, ge=1, le=50),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    clock: Clock = Depends(get_clock),
) -> DashboardAlertsResponse:
    return await service.get_dashboard_alerts(
        session,
        tenant=tenant,
        clock=clock,
        limit=limit,
    )
