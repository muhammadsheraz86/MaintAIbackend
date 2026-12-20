"""Company Settings routes (/api/v1/company)."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, File, Request, UploadFile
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
    get_storage_service,
    get_tenant_context,
)
from app.modules.company import service
from app.modules.company.schemas import CompanyResponse, UpdateCompanyRequest
from app.platform.image_ops import harden_image_bytes, read_upload_bounded
from app.platform.storage import StorageService

router = APIRouter(prefix="/company", tags=["company"])


@router.get(
    "",
    response_model=CompanyResponse,
    operation_id="company_get",
    summary="Get active organization profile, timezone, and logo URL",
)
async def company_get_endpoint(
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    storage: StorageService = Depends(get_storage_service),
) -> CompanyResponse:
    return await service.get_company(session, tenant=tenant, storage=storage)


@router.patch(
    "",
    response_model=CompanyResponse,
    operation_id="company_update",
    summary="Update organization name, industry, or IANA timezone (ADMIN only)",
)
async def company_update_endpoint(
    payload: UpdateCompanyRequest,
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    storage: StorageService = Depends(get_storage_service),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> CompanyResponse:
    await enforce_rate_limit(
        limiter,
        key=f"company_update:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_default_max,
        window_seconds=settings.rate_limit_default_window_seconds,
    )
    return await service.update_company(
        session,
        tenant=tenant,
        payload=payload,
        storage=storage,
        clock=clock,
    )


@router.post(
    "/logo",
    response_model=CompanyResponse,
    operation_id="company_upload_logo",
    summary="Upload organization logo image (ADMIN only, JPG/PNG/WEBP, max 10 MB)",
)
async def company_upload_logo_endpoint(
    request: Request,
    file: UploadFile = File(...),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    storage: StorageService = Depends(get_storage_service),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> CompanyResponse:
    await enforce_rate_limit(
        limiter,
        key=f"upload_logo:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_auth_max,
        window_seconds=settings.rate_limit_auth_window_seconds,
    )
    raw = await read_upload_bounded(file)
    loop = asyncio.get_running_loop()
    hardened = await loop.run_in_executor(request.app.state.cpu_executor, harden_image_bytes, raw)
    return await service.upload_logo(
        session,
        tenant=tenant,
        image=hardened,
        storage=storage,
        clock=clock,
    )
