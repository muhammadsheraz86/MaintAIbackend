"""Safety-locked fixtures for real PostgreSQL RLS integration tests (app_runtime role)."""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator
from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.clock import FakeClock
from app.core.config import Settings
from app.core.db import create_db_engine, create_session_factory
from app.core.rate_limit import InMemoryRateLimiter
from app.main import create_app
from tests.fakes import (
    FakeClerkClient,
    FakeEmbeddingProvider,
    FakeLLMProvider,
    FakeStorage,
    FakeTokenVerifier,
)


def require_safe_test_database() -> tuple[str, str]:
    """Refuse to run integration tests unless APP_ENV=test and TEST_DATABASE_URL != DATABASE_URL."""
    app_env = os.getenv("APP_ENV", "").strip().lower()
    test_url = os.getenv("TEST_DATABASE_URL", "").strip()
    prod_url = os.getenv("DATABASE_URL", "").strip()

    if app_env != "test":
        pytest.fail("Safety lock: APP_ENV must be 'test' to run integration tests.")
    if not test_url:
        pytest.fail(
            "TEST_DATABASE_URL is not configured. Provide a Neon test branch URL "
            "(running as non-owner app_runtime) or run via GitHub Actions CI."
        )
    if prod_url and test_url == prod_url:
        pytest.fail("Safety lock: TEST_DATABASE_URL must be distinct from DATABASE_URL.")
    return test_url, os.getenv("TEST_MIGRATION_DATABASE_URL", "").strip()


@pytest.fixture
async def test_db_engine() -> AsyncGenerator[AsyncEngine, None]:
    test_url, _ = require_safe_test_database()
    settings = Settings(_env_file=None, app_env="test", database_url=test_url)
    engine = create_db_engine(settings, url_override=test_url)
    try:
        # Confirm we are connected as a non-superuser NOBYPASSRLS role.
        async with engine.connect() as conn:
            row = (
                await conn.execute(
                    text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
                )
            ).one()
            if row.rolsuper or row.rolbypassrls:
                pytest.fail(
                    "Integration tests MUST connect as non-owner NOBYPASSRLS app_runtime role."
                )
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def test_session_factory(
    test_db_engine: AsyncEngine,
) -> async_sessionmaker[AsyncSession]:
    return create_session_factory(test_db_engine)


@pytest.fixture
async def test_app_context(
    test_db_engine: AsyncEngine,
    test_session_factory: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[tuple[AsyncClient, FakeTokenVerifier, FakeClerkClient], None]:
    test_url, _ = require_safe_test_database()
    settings = Settings(_env_file=None, app_env="test", database_url=test_url)
    verifier = FakeTokenVerifier()
    clerk = FakeClerkClient()
    clock = FakeClock(datetime(2026, 12, 19, 12, 0, tzinfo=UTC))
    limiter = InMemoryRateLimiter()
    storage = FakeStorage()
    embedder = FakeEmbeddingProvider()
    llm = FakeLLMProvider()
    app = create_app(
        settings=settings,
        token_verifier=verifier,
        clerk_client=clerk,
        rate_limiter=limiter,
        clock=clock,
        storage_service=storage,
        embedding_provider=embedder,
        llm_provider=llm,
        engine=test_db_engine,
        session_factory=test_session_factory,
    )
    transport = ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=transport, base_url="http://test") as client,
    ):
        yield client, verifier, clerk
