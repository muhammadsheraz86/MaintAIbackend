"""SQLAlchemy 2.0 declarative base, Neon async engine, and session lifecycle."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.core.config import Settings


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy ORM models."""


def create_db_engine(settings: Settings, *, url_override: str | None = None) -> AsyncEngine:
    """Create async SQLAlchemy engine tuned for Neon Free pooled connections."""
    raw_url = url_override or settings.database_url
    async_url = Settings.normalize_asyncpg_url(raw_url)
    return create_async_engine(
        async_url,
        echo=False,
        pool_pre_ping=True,
        pool_recycle=settings.db_pool_recycle_seconds,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        connect_args={
            # Required for PgBouncer transaction pooling (Neon pooled endpoint).
            "statement_cache_size": 0,
            "timeout": settings.db_connect_timeout_seconds,
        },
    )


def escape_like(value: str) -> str:
    """Escape SQL LIKE/ILIKE wildcards so user input matches literally."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Create async session factory with expire_on_commit disabled."""
    return async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        autoflush=False,
        expire_on_commit=False,
    )
