"""Fault Intake and Attachments routes (/api/v1/faults)."""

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
from app.models.domain import FaultStatus
from app.modules.faults import service
from app.modules.faults.schemas import (
    FaultAttachmentResponse,
    FaultCreateRequest,
    FaultListResponse,
    FaultResponse,
    FaultUpdateRequest,
)
from app.platform.image_ops import harden_image_bytes, read_upload_bounded
from app.platform.storage import StorageService

router = APIRouter(prefix="/faults", tags=["faults"])


@router.get(
    "",
    response_model=FaultListResponse,
    operation_id="faults_list",
    summary="List fault reports with optional equipment, status, critical, and search filters",
)
async def faults_list_endpoint(
    equipment_id: uuid.UUID | None = Query(default=None),
    fault_status: FaultStatus | None = Query(default=None, alias="status"),
    critical_only: bool = Query(default=False),
    q: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    storage: StorageService = Depends(get_storage_service),
) -> FaultListResponse:
    return await service.list_faults(
        session,
        tenant=tenant,
        storage=storage,
        equipment_id=equipment_id,
        status=fault_status,
        critical_only=critical_only,
        q=q,
        limit=limit,
        offset=offset,
    )


@router.post(
    "",
    response_model=FaultResponse,
    status_code=status.HTTP_201_CREATED,
    operation_id="faults_create",
    summary="Create a draft or submitted fault report (ENGINEER/MANAGER only; ADMIN read-only)",
)
async def faults_create_endpoint(
    payload: FaultCreateRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    storage: StorageService = Depends(get_storage_service),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> FaultResponse:
    await enforce_rate_limit(
        limiter,
        key=f"fault_write:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_default_max,
        window_seconds=settings.rate_limit_default_window_seconds,
    )
    result, replayed = await service.create_fault(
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
    "/{fault_id}",
    response_model=FaultResponse,
    operation_id="faults_get",
    summary="Get a single fault report with attachments (404 across tenants)",
)
async def faults_get_endpoint(
    fault_id: uuid.UUID,
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    storage: StorageService = Depends(get_storage_service),
) -> FaultResponse:
    return await service.get_fault(session, tenant=tenant, storage=storage, fault_id=fault_id)


@router.patch(
    "/{fault_id}",
    response_model=FaultResponse,
    operation_id="faults_update",
    summary="Update a draft fault report or submit it (ENGINEER/MANAGER only)",
)
async def faults_update_endpoint(
    fault_id: uuid.UUID,
    payload: FaultUpdateRequest,
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    storage: StorageService = Depends(get_storage_service),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> FaultResponse:
    await enforce_rate_limit(
        limiter,
        key=f"fault_write:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_default_max,
        window_seconds=settings.rate_limit_default_window_seconds,
    )
    return await service.update_fault(
        session,
        tenant=tenant,
        fault_id=fault_id,
        payload=payload,
        storage=storage,
        clock=clock,
    )


@router.post(
    "/{fault_id}/attachments",
    response_model=FaultAttachmentResponse,
    status_code=status.HTTP_201_CREATED,
    operation_id="faults_upload_attachment",
    summary="Upload a hardened fault image (max 5/fault, 10 MB, SHA-256 dedupe, draft only)",
)
async def faults_upload_attachment_endpoint(
    fault_id: uuid.UUID,
    request: Request,
    file: UploadFile = File(...),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    storage: StorageService = Depends(get_storage_service),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> FaultAttachmentResponse:
    await enforce_rate_limit(
        limiter,
        key=f"upload_fault:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_auth_max,
        window_seconds=settings.rate_limit_auth_window_seconds,
    )
    raw = await read_upload_bounded(file)
    loop = asyncio.get_running_loop()
    hardened = await loop.run_in_executor(request.app.state.cpu_executor, harden_image_bytes, raw)
    return await service.upload_attachment(
        session,
        tenant=tenant,
        fault_id=fault_id,
        image=hardened,
        storage=storage,
        clock=clock,
    )


@router.delete(
    "/{fault_id}/attachments/{attachment_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="faults_delete_attachment",
    summary="Delete a fault attachment while the fault is still draft",
)
async def faults_delete_attachment_endpoint(
    fault_id: uuid.UUID,
    attachment_id: uuid.UUID,
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    storage: StorageService = Depends(get_storage_service),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> Response:
    await enforce_rate_limit(
        limiter,
        key=f"fault_write:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_default_max,
        window_seconds=settings.rate_limit_default_window_seconds,
    )
    await service.delete_attachment(
        session,
        tenant=tenant,
        fault_id=fault_id,
        attachment_id=attachment_id,
        storage=storage,
        clock=clock,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
