"""Health check routes: liveness (/healthz) and readiness (/readyz)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.tenancy import get_app_settings, get_db_session

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: Literal["ok"]
    service: str = "maintai-backend"


class ReadinessChecks(BaseModel):
    database: bool
    pg_trgm: bool
    pgvector: bool
    clerk_configured: bool


class ReadinessResponse(BaseModel):
    status: Literal["ready", "degraded"]
    checks: ReadinessChecks


@router.get(
    "/healthz",
    response_model=HealthResponse,
    operation_id="healthz",
    summary="Liveness probe (no DB or rate limit)",
)
async def healthz() -> HealthResponse:
    return HealthResponse(status="ok")


@router.get(
    "/readyz",
    response_model=ReadinessResponse,
    operation_id="readyz",
    summary="Readiness probe verifying DB connectivity, extensions, and auth config",
)
async def readyz(
    response: Response,
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
) -> ReadinessResponse:
    db_ok = False
    trgm_ok = False
    vector_ok = False

    try:
        await session.execute(text("SELECT 1"))
        db_ok = True
        ext_rows = (
            (
                await session.execute(
                    text("SELECT extname FROM pg_extension WHERE extname IN ('pg_trgm', 'vector')")
                )
            )
            .scalars()
            .all()
        )
        ext_set = set(ext_rows)
        trgm_ok = "pg_trgm" in ext_set
        vector_ok = "vector" in ext_set
    except Exception:
        db_ok = False

    clerk_ok = bool(settings.resolved_clerk_jwks_url and settings.clerk_issuer)
    all_ready = db_ok and trgm_ok and vector_ok and (clerk_ok or settings.app_env != "prod")
    if not all_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return ReadinessResponse(
        status="ready" if all_ready else "degraded",
        checks=ReadinessChecks(
            database=db_ok,
            pg_trgm=trgm_ok,
            pgvector=vector_ok,
            clerk_configured=clerk_ok,
        ),
    )
