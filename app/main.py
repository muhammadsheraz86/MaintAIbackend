"""FastAPI application entrypoint and factory for MaintAI v2.1."""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from typing import Any

import sentry_sdk
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.auth import (
    ClerkIdentityClient,
    TokenVerifier,
    build_clerk_client,
    build_token_verifier,
)
from app.core.clock import Clock, SystemClock
from app.core.config import Settings, get_settings
from app.core.db import create_db_engine, create_session_factory
from app.core.errors import register_exception_handlers
from app.core.logging import (
    bind_log_context,
    clear_log_context,
    configure_logging,
    get_logger,
)
from app.core.rate_limit import RateLimiter, build_rate_limiter
from app.modules.analyses.router import router as analyses_router
from app.modules.analytics.router import router as analytics_router
from app.modules.company.router import router as company_router
from app.modules.dashboard.router import router as dashboard_router
from app.modules.equipment.router import router as equipment_router
from app.modules.faults.router import router as faults_router
from app.modules.health.router import router as health_router
from app.modules.knowledge.router import router as knowledge_router
from app.modules.maintenance.router import router as maintenance_router
from app.modules.members.router import router as members_router
from app.modules.notifications.router import router as notifications_router
from app.modules.profile.router import router as profile_router
from app.modules.search.router import router as search_router
from app.modules.work_orders.router import router as work_orders_router
from app.modules.workspace.router import router as workspace_router
from app.pipeline.engine import PipelineDeps, recover_stale_analyses
from app.pipeline.knowledge.loader import KnowledgeLibrary, load_knowledge_library
from app.platform.embeddings import EmbeddingProvider, build_embedding_provider
from app.platform.jobs import InProcessJobRunner, JobRunner
from app.platform.llm import LLMProvider, build_llm_provider
from app.platform.storage import StorageService, build_storage_service

logger = get_logger(__name__)


def _init_sentry(settings: Settings) -> None:
    """Initialize Sentry only when SENTRY_DSN is explicitly configured."""
    dsn = settings.sentry_dsn.strip()
    if not dsn:
        return

    def _scrub_event(event: Any, _hint: Any) -> Any:
        request_data = event.get("request") if isinstance(event, dict) else None
        if isinstance(request_data, dict):
            headers = request_data.get("headers")
            if isinstance(headers, dict):
                for key in list(headers.keys()):
                    if key.lower() in ("authorization", "cookie", "x-api-key"):
                        headers[key] = "[REDACTED]"
        return event

    sentry_sdk.init(
        dsn=dsn,
        environment=settings.app_env,
        traces_sample_rate=0.1,
        send_default_pii=False,
        before_send=_scrub_event,
    )


def create_app(
    *,
    settings: Settings | None = None,
    token_verifier: TokenVerifier | None = None,
    clerk_client: ClerkIdentityClient | None = None,
    rate_limiter: RateLimiter | None = None,
    clock: Clock | None = None,
    storage_service: StorageService | None = None,
    embedding_provider: EmbeddingProvider | None = None,
    llm_provider: LLMProvider | None = None,
    job_runner: JobRunner | None = None,
    knowledge_library: KnowledgeLibrary | None = None,
    engine: AsyncEngine | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> FastAPI:
    """Construct and configure the FastAPI application with injectable dependencies."""
    resolved_settings = settings or get_settings()
    configure_logging(resolved_settings.log_level)
    _init_sentry(resolved_settings)

    owns_engine = engine is None
    owns_limiter = rate_limiter is None

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        db_engine = engine or create_db_engine(resolved_settings)
        db_sessions = session_factory or create_session_factory(db_engine)
        limiter = rate_limiter or build_rate_limiter(resolved_settings.redis_url)
        cpu_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="maintai-cpu")
        storage = storage_service or build_storage_service(
            resolved_settings.cloudinary_url,
            executor=cpu_executor,
        )
        embedder = embedding_provider or build_embedding_provider(
            resolved_settings.gemini_api_key,
            resolved_settings.gemini_embedding_model,
        )
        llm = llm_provider or build_llm_provider(
            gemini_api_key=resolved_settings.gemini_api_key,
            gemini_observer_model=resolved_settings.gemini_observer_model,
            gemini_reasoner_model=resolved_settings.gemini_reasoner_model,
            groq_api_key=resolved_settings.groq_api_key,
            groq_vision_model=resolved_settings.groq_vision_model,
            groq_reasoner_model=resolved_settings.groq_reasoner_model,
        )
        jobs = job_runner or InProcessJobRunner(max_concurrency=2)
        kb_lib = knowledge_library or load_knowledge_library()
        app_clock = clock or SystemClock()

        app.state.settings = resolved_settings
        app.state.engine = db_engine
        app.state.session_factory = db_sessions
        app.state.token_verifier = token_verifier or build_token_verifier(resolved_settings)
        app.state.clerk_client = clerk_client or build_clerk_client(resolved_settings)
        app.state.rate_limiter = limiter
        app.state.clock = app_clock
        app.state.cpu_executor = cpu_executor
        app.state.storage_service = storage
        app.state.embedding_provider = embedder
        app.state.llm_provider = llm
        app.state.job_runner = jobs
        app.state.knowledge_library = kb_lib
        app.state.pipeline_deps = PipelineDeps(
            session_factory=db_sessions,
            storage=storage,
            llm=llm,
            embedder=embedder,
            jobs=jobs,
            knowledge_library=kb_lib,
            cpu_executor=cpu_executor,
            settings=resolved_settings,
            clock=app_clock,
        )

        # Recover stale 'processing' rows left behind by Render restarts (ADR-007).
        if resolved_settings.app_env != "test":
            await recover_stale_analyses(db_sessions, stale_minutes=5)

        logger.info(
            "app_started",
            env=resolved_settings.app_env,
            yaml_categories=len(kb_lib.loaded_categories),
        )
        try:
            yield
        finally:
            await jobs.shutdown()
            cpu_executor.shutdown(wait=False)
            if owns_limiter:
                await limiter.close()
            if owns_engine:
                await db_engine.dispose()
            logger.info("app_stopped")

    app = FastAPI(
        title="MaintAI API",
        version="2.1.0",
        description=(
            "Multi-tenant AI maintenance copilot backend for industrial plant teams. "
            "AI outputs are advisory suggestions only and never replace site safety procedures."
        ),
        openapi_url=f"{resolved_settings.api_prefix}/openapi.json",
        docs_url=f"{resolved_settings.api_prefix}/docs"
        if not resolved_settings.is_production
        else None,
        redoc_url=None,
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "X-Organization-Id",
            "Idempotency-Key",
            "X-Request-ID",
        ],
        expose_headers=["X-Request-ID", "Retry-After"],
    )

    _safe_req_id_re = re.compile(r"^[A-Za-z0-9._\-]{1,64}$")

    @app.middleware("http")
    async def request_context_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        incoming_req_id = request.headers.get("X-Request-ID", "").strip()
        req_id = incoming_req_id if _safe_req_id_re.match(incoming_req_id) else str(uuid.uuid4())
        clear_log_context()
        bind_log_context(request_id=req_id)

        start = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
        finally:
            duration_ms = round((time.perf_counter() - start) * 1000, 2)
            logger.info(
                "http_request",
                method=request.method,
                path=request.url.path,
                status_code=status_code,
                duration_ms=duration_ms,
            )
            clear_log_context()

        response.headers["X-Request-ID"] = req_id
        return response

    register_exception_handlers(app)

    # Expose /healthz & /readyz at both root (for Render healthCheckPath) and /api/v1.
    app.include_router(health_router, include_in_schema=False)
    api_prefix = resolved_settings.api_prefix
    app.include_router(health_router, prefix=api_prefix)
    app.include_router(workspace_router, prefix=api_prefix)
    app.include_router(members_router, prefix=api_prefix)
    app.include_router(profile_router, prefix=api_prefix)
    app.include_router(company_router, prefix=api_prefix)
    app.include_router(equipment_router, prefix=api_prefix)
    app.include_router(knowledge_router, prefix=api_prefix)
    app.include_router(faults_router, prefix=api_prefix)
    app.include_router(analyses_router, prefix=api_prefix)
    app.include_router(maintenance_router, prefix=api_prefix)
    app.include_router(work_orders_router, prefix=api_prefix)
    app.include_router(notifications_router, prefix=api_prefix)
    app.include_router(dashboard_router, prefix=api_prefix)
    app.include_router(analytics_router, prefix=api_prefix)
    app.include_router(search_router, prefix=api_prefix)

    return app


app = create_app()
