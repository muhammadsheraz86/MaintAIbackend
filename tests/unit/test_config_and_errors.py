"""Unit tests for configuration, clock/timezone helpers, logging redaction, and test safety lock."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.core.clock import FakeClock, org_today, to_org_date, validate_iana_timezone
from app.core.config import Settings
from app.core.logging import redact_secrets


def test_normalize_asyncpg_url() -> None:
    assert (
        Settings.normalize_asyncpg_url("postgres://u:p@host/db?sslmode=require")
        == "postgresql+asyncpg://u:p@host/db?ssl=require"
    )
    assert (
        Settings.normalize_asyncpg_url(
            "postgresql://u:p@host/db?sslmode=verify-full&channel_binding=require"
        )
        == "postgresql+asyncpg://u:p@host/db?ssl=verify-full"
    )
    assert (
        Settings.normalize_asyncpg_url("postgresql://u:p@host/db")
        == "postgresql+asyncpg://u:p@host/db"
    )


def test_settings_optional_services_default_empty() -> None:
    settings = Settings(_env_file=None)
    assert settings.sentry_dsn == ""
    assert settings.langfuse_public_key == ""
    assert settings.groq_api_key == ""
    assert settings.redis_url == ""
    assert settings.ai_vision_mode == "batched"
    assert settings.ai_daily_limit_per_org == 50


def test_settings_jwks_derived_from_issuer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLERK_JWKS_URL", raising=False)
    settings = Settings(
        _env_file=None,
        clerk_issuer="https://example.clerk.accounts.dev/",
        clerk_jwks_url="",
    )
    assert (
        settings.resolved_clerk_jwks_url
        == "https://example.clerk.accounts.dev/.well-known/jwks.json"
    )


def test_timezone_validation_and_org_date_boundary() -> None:
    assert validate_iana_timezone("Asia/Karachi") == "Asia/Karachi"
    with pytest.raises(ValueError, match="Invalid IANA timezone"):
        validate_iana_timezone("Mars/Olympus_Mons")

    # 2026-12-19 20:30 UTC == 2026-12-20 01:30 PKT (UTC+5)
    utc_dt = datetime(2026, 12, 19, 20, 30, tzinfo=UTC)
    clock = FakeClock(utc_dt)
    assert to_org_date(utc_dt, "UTC").isoformat() == "2026-12-19"
    assert org_today(clock, "Asia/Karachi").isoformat() == "2026-12-20"


def test_structlog_redacts_secrets_and_base64() -> None:
    event = {
        "event": "auth_debug",
        "authorization": "Bearer eyJhbGciOiJSUzI1NiJ9.secret.sig",
        "api_key": "sk-live-12345",
        "nested": {
            "clerk_secret_key": "sk_test_xyz",
            "note": "Authorization header Bearer abc.def.ghi",
            "img": "data:image/png;base64," + "A" * 64,
        },
    }
    redacted = redact_secrets(None, "info", event)
    assert redacted["authorization"] == "[REDACTED]"
    assert redacted["api_key"] == "[REDACTED]"
    assert redacted["nested"]["clerk_secret_key"] == "[REDACTED]"
    assert redacted["nested"]["note"] == "Authorization header Bearer [REDACTED]"
    assert redacted["nested"]["img"] == "[REDACTED_BASE64]"
