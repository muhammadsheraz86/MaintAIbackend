"""Workspace provisioning router."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.idempotency import normalize_idempotency_key
from app.core.rate_limit import RateLimiter, enforce_rate_limit
from app.core.tenancy import (
    AuthenticatedUser,
    get_app_settings,
    get_current_user,
    get_db_session,
    get_rate_limiter,
)
from app.modules.workspace.schemas import WorkspaceProvisionRequest, WorkspaceProvisionResponse
from app.modules.workspace.service import provision_workspace

router = APIRouter(prefix="/workspace", tags=["workspace"])


@router.post(
    "/provision",
    response_model=WorkspaceProvisionResponse,
    status_code=status.HTTP_201_CREATED,
    operation_id="workspace_provision",
    summary="Provision a new organization workspace with the caller as first ADMIN",
)
async def workspace_provision_endpoint(
    payload: WorkspaceProvisionRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
) -> WorkspaceProvisionResponse:
    await enforce_rate_limit(
        limiter,
        key=f"provision:{current_user.id}",
        limit=settings.rate_limit_auth_max,
        window_seconds=settings.rate_limit_auth_window_seconds,
    )
    normalized_key = normalize_idempotency_key(idempotency_key)
    result = await provision_workspace(
        session,
        user_id=current_user.id,
        payload=payload,
        idempotency_key=normalized_key,
    )
    if result.replayed:
        response.status_code = status.HTTP_200_OK
    return result
