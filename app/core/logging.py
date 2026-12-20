"""Structured JSON logging via structlog with contextvars and secret redaction."""

from __future__ import annotations

import logging
import re
import sys
from contextvars import ContextVar
from typing import Any

import structlog

request_id_var: ContextVar[str] = ContextVar("request_id", default="")
user_id_var: ContextVar[str] = ContextVar("user_id", default="")
org_id_var: ContextVar[str] = ContextVar("org_id", default="")

_SENSITIVE_KEY_PARTS = (
    "password",
    "secret",
    "token",
    "authorization",
    "api_key",
    "apikey",
    "cookie",
    "database_url",
    "clerk_secret",
    "cloudinary_url",
    "redis_url",
    "dsn",
)
_DATA_URI_RE = re.compile(r"data:[a-zA-Z0-9/+.-]+;base64,[A-Za-z0-9+/=]{32,}")
_BEARER_RE = re.compile(r"Bearer\s+[A-Za-z0-9._\-]+", re.IGNORECASE)


def get_request_id() -> str:
    return request_id_var.get()


def bind_log_context(
    *,
    request_id: str | None = None,
    user_id: str | None = None,
    org_id: str | None = None,
) -> None:
    if request_id is not None:
        request_id_var.set(request_id)
    if user_id is not None:
        user_id_var.set(user_id)
    if org_id is not None:
        org_id_var.set(org_id)


def clear_log_context() -> None:
    request_id_var.set("")
    user_id_var.set("")
    org_id_var.set("")


def _redact_value(value: Any) -> Any:
    if isinstance(value, str):
        redacted = _DATA_URI_RE.sub("[REDACTED_BASE64]", value)
        return _BEARER_RE.sub("Bearer [REDACTED]", redacted)
    if isinstance(value, dict):
        return {
            k: "[REDACTED]" if _is_sensitive_key(str(k)) else _redact_value(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    return value


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return any(part in lowered for part in _SENSITIVE_KEY_PARTS)


def redact_secrets(
    _logger: Any, _method_name: str, event_dict: structlog.types.EventDict
) -> structlog.types.EventDict:
    """Structlog processor that scrubs secrets, tokens, and base64 payloads."""
    cleaned: dict[str, Any] = {}
    for key, value in event_dict.items():
        if _is_sensitive_key(key):
            cleaned[key] = "[REDACTED]"
        else:
            cleaned[key] = _redact_value(value)
    return cleaned


def inject_contextvars(
    _logger: Any, _method_name: str, event_dict: structlog.types.EventDict
) -> structlog.types.EventDict:
    """Attach request/user/org contextvars to every structured log event."""
    if req_id := request_id_var.get():
        event_dict.setdefault("request_id", req_id)
    if uid := user_id_var.get():
        event_dict.setdefault("user_id", uid)
    if oid := org_id_var.get():
        event_dict.setdefault("org_id", oid)
    return event_dict


def configure_logging(log_level: str = "INFO") -> None:
    """Configure stdlib logging + structlog JSON output."""
    numeric_level = getattr(logging, log_level.upper(), logging.INFO)
    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=numeric_level,
        force=True,
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            inject_contextvars,
            structlog.stdlib.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            redact_secrets,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    logger: structlog.stdlib.BoundLogger = structlog.get_logger(name)
    return logger
