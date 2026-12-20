"""User Profile routes (/api/v1/profile)."""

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
from app.modules.profile import service
from app.modules.profile.schemas import ProfileResponse, UpdateProfileRequest
from app.platform.image_ops import harden_image_bytes, read_upload_bounded
from app.platform.storage import StorageService

router = APIRouter(prefix="/profile", tags=["profile"])


@router.get(
    "",
    response_model=ProfileResponse,
    operation_id="profile_get",
    summary="Get the authenticated user's profile, theme, and active workspace memberships",
)
async def profile_get_endpoint(
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    storage: StorageService = Depends(get_storage_service),
) -> ProfileResponse:
    return await service.get_profile(session, tenant=tenant, storage=storage)


@router.patch(
    "",
    response_model=ProfileResponse,
    operation_id="profile_update",
    summary="Update personal details (full_name, designation, theme) for the caller only",
)
async def profile_update_endpoint(
    payload: UpdateProfileRequest,
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    storage: StorageService = Depends(get_storage_service),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> ProfileResponse:
    await enforce_rate_limit(
        limiter,
        key=f"profile_update:{tenant.user.id}",
        limit=settings.rate_limit_default_max,
        window_seconds=settings.rate_limit_default_window_seconds,
    )
    return await service.update_profile(
        session,
        tenant=tenant,
        payload=payload,
        storage=storage,
        clock=clock,
    )


@router.post(
    "/avatar",
    response_model=ProfileResponse,
    operation_id="profile_upload_avatar",
    summary="Upload a hardened avatar image (JPG/PNG/WEBP, max 10 MB, EXIF stripped)",
)
async def profile_upload_avatar_endpoint(
    request: Request,
    file: UploadFile = File(...),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    storage: StorageService = Depends(get_storage_service),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> ProfileResponse:
    await enforce_rate_limit(
        limiter,
        key=f"upload_avatar:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_auth_max,
        window_seconds=settings.rate_limit_auth_window_seconds,
    )
    raw = await read_upload_bounded(file)
    loop = asyncio.get_running_loop()
    hardened = await loop.run_in_executor(request.app.state.cpu_executor, harden_image_bytes, raw)
    return await service.upload_avatar(
        session,
        tenant=tenant,
        image=hardened,
        storage=storage,
        clock=clock,
    )
