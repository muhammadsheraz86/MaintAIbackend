"""Analytics routes (/api/v1/analytics)."""

from __future__ import annotations

import uuid
from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.tenancy import TenantContext, get_clock, get_db_session, get_tenant_context
from app.models.domain import Department
from app.modules.analytics import service
from app.modules.analytics.schemas import AnalyticsOverviewResponse

router = APIRouter(prefix="/analytics", tags=["analytics"])


@router.get(
    "/overview",
    response_model=AnalyticsOverviewResponse,
    operation_id="analytics_overview",
    summary="Filterable maintenance analytics KPIs & 6 chart datasets (SQL aggregates only)",
)
async def analytics_overview_endpoint(
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
    department: Department | None = Query(default=None),
    equipment_id: uuid.UUID | None = Query(default=None),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    clock: Clock = Depends(get_clock),
) -> AnalyticsOverviewResponse:
    return await service.get_analytics_overview(
        session,
        tenant=tenant,
        clock=clock,
        from_date=from_date,
        to_date=to_date,
        department=department,
        equipment_id=equipment_id,
    )
