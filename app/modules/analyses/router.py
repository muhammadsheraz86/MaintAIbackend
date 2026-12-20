"""AI Analyses routes (run/retry, polling, SSE with 15s heartbeats, review, steps, chat)."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncGenerator

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.config import Settings
from app.core.idempotency import normalize_idempotency_key
from app.core.rate_limit import RateLimiter, enforce_rate_limit
from app.core.tenancy import (
    TenantContext,
    bind_tenant_rls,
    get_app_settings,
    get_clock,
    get_db_session,
    get_rate_limiter,
    get_tenant_context,
)
from app.modules.analyses import service
from app.modules.analyses.schemas import (
    AnalysisChatTurnResponse,
    AnalysisMessageCreateRequest,
    AnalysisMessageListResponse,
    AnalysisResponse,
    AnalysisReviewRequest,
    AnalysisRunRequest,
    AnalysisStepState,
    AnalysisStepUpdateRequest,
)
from app.pipeline.engine import PipelineDeps

router = APIRouter(tags=["analyses"])


def get_pipeline_deps(request: Request) -> PipelineDeps:
    deps: PipelineDeps = request.app.state.pipeline_deps
    return deps


@router.post(
    "/faults/{fault_id}/analyses",
    response_model=AnalysisResponse,
    status_code=status.HTTP_202_ACCEPTED,
    operation_id="analyses_run",
    summary="Queue a new AI analysis attempt on an existing fault report (202 Accepted)",
)
async def analyses_run_endpoint(
    fault_id: uuid.UUID,
    payload: AnalysisRunRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    deps: PipelineDeps = Depends(get_pipeline_deps),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> AnalysisResponse:
    await enforce_rate_limit(
        limiter,
        key=f"ai_run:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_auth_max,
        window_seconds=settings.rate_limit_auth_window_seconds,
    )
    result, replayed = await service.run_or_retry_analysis(
        session,
        tenant=tenant,
        fault_id=fault_id,
        payload=payload,
        deps=deps,
        settings=settings,
        clock=clock,
        idempotency_key=normalize_idempotency_key(idempotency_key),
    )
    if replayed:
        response.status_code = status.HTTP_200_OK
    return result


@router.get(
    "/analyses/{analysis_id}",
    response_model=AnalysisResponse,
    operation_id="analyses_get",
    summary="Get analysis status, stage timings, validated structured result, and step states",
)
async def analyses_get_endpoint(
    analysis_id: uuid.UUID,
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
) -> AnalysisResponse:
    return await service.get_analysis(session, tenant=tenant, analysis_id=analysis_id)


@router.get(
    "/analyses/{analysis_id}/stream",
    operation_id="analyses_stream",
    summary="SSE progress stream (Authorization Bearer header only, 15s heartbeat pings)",
)
async def analyses_stream_endpoint(
    analysis_id: uuid.UUID,
    request: Request,
    tenant: TenantContext = Depends(get_tenant_context),
    deps: PipelineDeps = Depends(get_pipeline_deps),
) -> StreamingResponse:
    # Subscribe BEFORE reading snapshot so a completion between read and subscribe is never lost.
    queue = deps.jobs.subscribe(analysis_id)
    try:
        # Use a short-lived session so the pooled Neon connection is released immediately
        # rather than held open for the entire lifetime of the SSE stream.
        async with request.app.state.session_factory() as read_session:
            await bind_tenant_rls(read_session, tenant.organization_id)
            initial = await service.get_analysis(
                read_session, tenant=tenant, analysis_id=analysis_id
            )
    except Exception:
        deps.jobs.unsubscribe(analysis_id, queue)
        raise

    if initial.status.value in ("ready", "failed"):
        deps.jobs.unsubscribe(analysis_id, queue)

    async def _event_gen() -> AsyncGenerator[str, None]:
        try:
            snapshot = {
                "analysis_id": str(initial.id),
                "status": initial.status.value,
                "stage": initial.stage.value,
                "stage_timings_ms": initial.stage_timings_ms,
            }
            yield f"event: stage\ndata: {json.dumps(snapshot)}\n\n"
            if initial.status.value in ("ready", "failed"):
                return

            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"event: stage\ndata: {json.dumps(event)}\n\n"
                    if event.get("status") in ("ready", "failed"):
                        return
                except TimeoutError:
                    # Render proxy timeout survival heartbeat.
                    yield ": heartbeat\n\n"
        finally:
            if initial.status.value not in ("ready", "failed"):
                deps.jobs.unsubscribe(analysis_id, queue)

    return StreamingResponse(
        _event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post(
    "/analyses/{analysis_id}/review",
    response_model=AnalysisResponse,
    operation_id="analyses_review",
    summary="Record engineer review & verified finding (requires verified_evidence)",
)
async def analyses_review_endpoint(
    analysis_id: uuid.UUID,
    payload: AnalysisReviewRequest,
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> AnalysisResponse:
    await enforce_rate_limit(
        limiter,
        key=f"ai_review:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_default_max,
        window_seconds=settings.rate_limit_default_window_seconds,
    )
    return await service.review_analysis(
        session,
        tenant=tenant,
        analysis_id=analysis_id,
        payload=payload,
        clock=clock,
    )


@router.patch(
    "/analyses/{analysis_id}/steps/{step_index}",
    response_model=AnalysisStepState,
    operation_id="analyses_update_step",
    summary="Check off or annotate a troubleshooting step (does not confirm root cause)",
)
async def analyses_update_step_endpoint(
    analysis_id: uuid.UUID,
    step_index: int,
    payload: AnalysisStepUpdateRequest,
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> AnalysisStepState:
    await enforce_rate_limit(
        limiter,
        key=f"ai_step:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_default_max,
        window_seconds=settings.rate_limit_default_window_seconds,
    )
    return await service.update_step(
        session,
        tenant=tenant,
        analysis_id=analysis_id,
        step_index=step_index,
        payload=payload,
        clock=clock,
    )


@router.get(
    "/analyses/{analysis_id}/messages",
    response_model=AnalysisMessageListResponse,
    operation_id="analyses_messages_list",
    summary="List follow-up assistant chat messages for an analysis",
)
async def analyses_messages_list_endpoint(
    analysis_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
) -> AnalysisMessageListResponse:
    return await service.list_messages(
        session, tenant=tenant, analysis_id=analysis_id, limit=limit, offset=offset
    )


@router.post(
    "/analyses/{analysis_id}/messages",
    response_model=AnalysisChatTurnResponse,
    status_code=status.HTTP_201_CREATED,
    operation_id="analyses_messages_create",
    summary="Send a follow-up question to MaintAI copilot (safety & citation guarded)",
)
async def analyses_messages_create_endpoint(
    analysis_id: uuid.UUID,
    payload: AnalysisMessageCreateRequest,
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    deps: PipelineDeps = Depends(get_pipeline_deps),
    limiter: RateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_app_settings),
    clock: Clock = Depends(get_clock),
) -> AnalysisChatTurnResponse:
    await enforce_rate_limit(
        limiter,
        key=f"ai_chat:{tenant.organization_id}:{tenant.user.id}",
        limit=settings.rate_limit_auth_max,
        window_seconds=settings.rate_limit_auth_window_seconds,
    )
    return await service.post_chat_message(
        session,
        tenant=tenant,
        analysis_id=analysis_id,
        payload=payload,
        llm=deps.llm,
        clock=clock,
    )
