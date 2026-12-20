"""Equipment Register routes (/api/v1/equipment)."""

from __future__ import annotations

import asyncio
import uuid

from fastapi import APIRouter, Depends, File, Header, Query, Request, Response, UploadFile, status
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
    get_storage_service,
    get_tenant_context,
)
from app.models.domain import Department, EquipmentCategory, OperatingStatus
from app.modules.equipment import service
from app.modules.equipment.schemas import (
    EquipmentCreateRequest,
    EquipmentListResponse,
    EquipmentResponse,
    EquipmentUpdateRequest,
)
from app.platform.image_ops import harden_image_bytes, read_upload_bounded
from app.platform.storage import StorageService

router = APIRouter(prefix="/equipment", tags=["equipment"])


@router.get(
    "",
    response_model=EquipmentListResponse,
    operation_id="equipment_list",
    summary="List equipment with filters, pagination, and 5 non-archived KPI counts",
)
async def equipment_list_endpoint(
    include_archived: bool = Query(default=False),
    archived_only: bool = Query(default=False),
    category: EquipmentCategory | None = Query(default=None),
    department: Department | None = Query(default=None),
    operating_status: OperatingStatus | None = Query(default=None, alias="status"),
    q: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    storage: StorageService = Depends(get_storage_service),
) -> EquipmentListResponse:
    return await service.list_equipment(
        session,
        tenant=tenant,
        storage=storage,
        include_archived=include_archived,
        archived_only=archived_only,
        category=category,
        department=department,
        operating_status=operating_status,
        q=q,
        limit=limit,
        offset=offset,
    )


@router.post(
    "",
    response_model=EquipmentResponse,
    status_code=status.HTTP_201_CREATED,
    operation_id="equipment_create",
    summary="Register a new equipment asset with unique case-insensitive code per org",
)
async def equipment_create_endpoint(
    payload: EquipmentCreateRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    storage: StorageService = Depends(get_storage_service),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> EquipmentResponse:
    await enforce_rate_limit(
        limiter,
        key=f"equipment_write:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_default_max,
        window_seconds=settings.rate_limit_default_window_seconds,
    )
    result, replayed = await service.create_equipment(
        session,
        tenant=tenant,
        payload=payload,
        storage=storage,
        settings=settings,
        clock=clock,
        idempotency_key=normalize_idempotency_key(idempotency_key),
    )
    if replayed:
        response.status_code = status.HTTP_200_OK
    return result


@router.get(
    "/{equipment_id}",
    response_model=EquipmentResponse,
    operation_id="equipment_get",
    summary="Get a single equipment record by UUID (404 across tenants)",
)
async def equipment_get_endpoint(
    equipment_id: uuid.UUID,
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    storage: StorageService = Depends(get_storage_service),
) -> EquipmentResponse:
    return await service.get_equipment(
        session,
        tenant=tenant,
        storage=storage,
        equipment_id=equipment_id,
    )


@router.patch(
    "/{equipment_id}",
    response_model=EquipmentResponse,
    operation_id="equipment_update",
    summary="Update simplified equipment fields",
)
async def equipment_update_endpoint(
    equipment_id: uuid.UUID,
    payload: EquipmentUpdateRequest,
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    storage: StorageService = Depends(get_storage_service),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> EquipmentResponse:
    await enforce_rate_limit(
        limiter,
        key=f"equipment_write:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_default_max,
        window_seconds=settings.rate_limit_default_window_seconds,
    )
    return await service.update_equipment(
        session,
        tenant=tenant,
        equipment_id=equipment_id,
        payload=payload,
        storage=storage,
        clock=clock,
    )


@router.post(
    "/{equipment_id}/archive",
    response_model=EquipmentResponse,
    operation_id="equipment_archive",
    summary="Archive equipment (MANAGER/ADMIN only; blocked if active PM/WO exists)",
)
async def equipment_archive_endpoint(
    equipment_id: uuid.UUID,
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    storage: StorageService = Depends(get_storage_service),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> EquipmentResponse:
    await enforce_rate_limit(
        limiter,
        key=f"equipment_archive:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_default_max,
        window_seconds=settings.rate_limit_default_window_seconds,
    )
    return await service.archive_equipment(
        session,
        tenant=tenant,
        equipment_id=equipment_id,
        storage=storage,
        clock=clock,
    )


@router.post(
    "/{equipment_id}/photo",
    response_model=EquipmentResponse,
    operation_id="equipment_upload_photo",
    summary="Upload a hardened equipment photo (JPG/PNG/WEBP, max 10 MB, EXIF stripped)",
)
async def equipment_upload_photo_endpoint(
    equipment_id: uuid.UUID,
    request: Request,
    file: UploadFile = File(...),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    storage: StorageService = Depends(get_storage_service),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> EquipmentResponse:
    await enforce_rate_limit(
        limiter,
        key=f"upload_equipment_photo:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_auth_max,
        window_seconds=settings.rate_limit_auth_window_seconds,
    )
    raw = await read_upload_bounded(file)
    loop = asyncio.get_running_loop()
    hardened = await loop.run_in_executor(request.app.state.cpu_executor, harden_image_bytes, raw)
    return await service.upload_equipment_photo(
        session,
        tenant=tenant,
        equipment_id=equipment_id,
        image=hardened,
        storage=storage,
        clock=clock,
    )
