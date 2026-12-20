"""Application configuration via pydantic-settings."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Environment
    app_env: Literal["dev", "test", "staging", "prod"] = "dev"
    log_level: str = "INFO"
    api_prefix: str = "/api/v1"
    cors_origins: str = "http://localhost:5173,http://localhost:3000"
    frontend_url: str = "http://localhost:5173"

    # Database (Neon PostgreSQL)
    database_url: str = "postgresql+asyncpg://app_runtime:dev@localhost:5432/maintai_dev"
    migration_database_url: str = ""
    test_database_url: str = ""
    test_migration_database_url: str = ""

    # DB pool settings tuned for Neon free-tier (5m autosuspend, PgBouncer pooler)
    db_pool_size: int = 5
    db_max_overflow: int = 5
    db_pool_recycle_seconds: int = 300
    db_connect_timeout_seconds: int = 15

    # Clerk Authentication
    clerk_secret_key: str = ""
    clerk_issuer: str = ""
    clerk_jwks_url: str = ""
    clerk_authorized_parties: str = "http://localhost:5173,http://localhost:3000"
    clerk_jwks_ttl_seconds: int = 3600
    clerk_http_timeout_seconds: float = 10.0

    # Cloudinary (Phase 2+)
    cloudinary_url: str = ""

    # Google Gemini & AI/RAG quotas (Phase 3/4+)
    gemini_api_key: str = ""
    gemini_observer_model: str = "gemini-2.5-flash"
    gemini_reasoner_model: str = "gemini-2.5-flash"
    gemini_embedding_model: str = "gemini-embedding-001"
    ai_vision_mode: Literal["batched", "per_image"] = "batched"
    ai_daily_limit_per_org: int = 50
    max_zoom_crops: int = 2
    rag_max_docs_per_org: int = 20
    rag_max_chunks_per_doc: int = 250

    # Groq optional fallback (Phase 4+)
    groq_api_key: str = ""
    groq_vision_model: str = ""
    groq_reasoner_model: str = ""

    # Upstash Redis (optional; in-memory fallback when unset)
    redis_url: str = ""
    rate_limit_default_max: int = 60
    rate_limit_default_window_seconds: int = 60
    rate_limit_auth_max: int = 20
    rate_limit_auth_window_seconds: int = 60

    # Idempotency
    idempotency_ttl_hours: int = 24

    # Optional telemetry
    sentry_dsn: str = ""
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"

    # Demo seed overrides (Phase 6)
    demo_admin_email: str = ""
    demo_manager_email: str = ""
    demo_engineer_email: str = ""

    @field_validator("api_prefix")
    @classmethod
    def _normalize_prefix(cls, value: str) -> str:
        prefix = value.strip()
        if not prefix.startswith("/"):
            prefix = f"/{prefix}"
        return prefix.rstrip("/") or "/api/v1"

    @property
    def cors_origin_list(self) -> list[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]

    @property
    def authorized_party_list(self) -> list[str]:
        return [item.strip() for item in self.clerk_authorized_parties.split(",") if item.strip()]

    @property
    def resolved_clerk_jwks_url(self) -> str:
        if self.clerk_jwks_url.strip():
            return self.clerk_jwks_url.strip()
        if self.clerk_issuer.strip():
            return f"{self.clerk_issuer.rstrip('/')}/.well-known/jwks.json"
        return ""

    @property
    def is_production(self) -> bool:
        return self.app_env == "prod"

    @staticmethod
    def normalize_asyncpg_url(url: str) -> str:
        """Ensure postgres URL uses SQLAlchemy asyncpg dialect and asyncpg-safe query params."""
        cleaned = url.strip()
        if cleaned.startswith("postgres://"):
            cleaned = "postgresql+asyncpg://" + cleaned[len("postgres://") :]
        elif cleaned.startswith("postgresql://"):
            cleaned = "postgresql+asyncpg://" + cleaned[len("postgresql://") :]
        parsed = urlparse(cleaned)
        if not parsed.query:
            return cleaned
        params: list[tuple[str, str]] = []
        for k, v in parse_qsl(parsed.query, keep_blank_values=True):
            lower_k = k.lower()
            if lower_k == "sslmode":
                # asyncpg uses `ssl` rather than libpq `sslmode`.
                params.append(("ssl", v))
            elif lower_k == "channel_binding":
                # Neon dashboard URLs include libpq-only channel_binding which asyncpg rejects.
                continue
            else:
                params.append((k, v))
        return urlunparse(parsed._replace(query=urlencode(params)))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached runtime Settings instance."""
    return Settings()
