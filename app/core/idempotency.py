"""Idempotency-Key hashing, replay lookup, and conflict enforcement."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.errors import AppError, ErrorCode
from app.models.core import IdempotencyKey


def hash_request_payload(payload: Any) -> str:
    """Compute canonical SHA-256 hex digest of a JSON-serializable payload."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def normalize_idempotency_key(raw_key: str | None) -> str | None:
    """Validate and trim Idempotency-Key header value."""
    if raw_key is None:
        return None
    cleaned = raw_key.strip()
    if not cleaned:
        return None
    if len(cleaned) > 128:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="Idempotency-Key header cannot exceed 128 characters",
        )
    return cleaned


@dataclass(frozen=True, slots=True)
class IdempotencyReplay:
    """Saved response returned on a matching Idempotency-Key retry."""

    status_code: int
    response_body: dict[str, Any]


async def check_idempotency(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    user_id: uuid.UUID,
    route: str,
    key: str | None,
    request_hash: str,
    clock: Clock,
) -> IdempotencyReplay | None:
    """Check existing tenant-scoped idempotency record.

    Returns IdempotencyReplay if an unexpired matching key + hash exists.
    Raises 409 CONFLICT if key exists with a different request hash.
    """
    if key is None:
        return None
    stmt = select(IdempotencyKey).where(
        IdempotencyKey.organization_id == organization_id,
        IdempotencyKey.user_id == user_id,
        IdempotencyKey.route == route,
        IdempotencyKey.key == key,
    )
    existing = (await session.execute(stmt)).scalar_one_or_none()
    if existing is None:
        return None
    if existing.expires_at <= clock.now_utc():
        await session.delete(existing)
        await session.flush()
        return None
    if existing.request_hash != request_hash:
        raise AppError(
            code=ErrorCode.CONFLICT,
            message="Idempotency-Key was already used with a different request payload",
        )
    return IdempotencyReplay(
        status_code=existing.status_code,
        response_body=dict(existing.response_body),
    )


async def save_idempotency(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    user_id: uuid.UUID,
    route: str,
    key: str | None,
    request_hash: str,
    status_code: int,
    response_body: dict[str, Any],
    clock: Clock,
    ttl_hours: int = 24,
) -> None:
    """Persist response body for future idempotent retries inside the same transaction."""
    if key is None:
        return
    now = clock.now_utc()
    record = IdempotencyKey(
        organization_id=organization_id,
        user_id=user_id,
        route=route,
        key=key,
        request_hash=request_hash,
        status_code=status_code,
        response_body=response_body,
        expires_at=now + timedelta(hours=ttl_hours),
        created_at=now,
    )
    session.add(record)
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise AppError(
            code=ErrorCode.CONFLICT,
            message="Concurrent request with the same Idempotency-Key is already in progress",
        ) from exc
