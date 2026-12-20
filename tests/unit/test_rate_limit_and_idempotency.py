"""Unit tests for sliding-window rate limiter, Lua script structure, and idempotency hashing."""

from __future__ import annotations

import pytest

from app.core.errors import AppError, ErrorCode
from app.core.idempotency import hash_request_payload, normalize_idempotency_key
from app.core.rate_limit import (
    SLIDING_WINDOW_LUA,
    InMemoryRateLimiter,
    enforce_rate_limit,
)


async def test_in_memory_rate_limiter_enforces_window() -> None:
    limiter = InMemoryRateLimiter()
    try:
        r1 = await limiter.check("u:1", limit=2, window_seconds=60)
        r2 = await limiter.check("u:1", limit=2, window_seconds=60)
        assert r1.allowed and r1.remaining == 1
        assert r2.allowed and r2.remaining == 0

        with pytest.raises(AppError) as exc:
            await enforce_rate_limit(limiter, key="u:1", limit=2, window_seconds=60)
        assert exc.value.code == ErrorCode.RATE_LIMITED
        assert "Retry-After" in exc.value.headers

        # Separate key is unaffected
        other = await limiter.check("u:2", limit=2, window_seconds=60)
        assert other.allowed
    finally:
        await limiter.close()


def test_lua_script_contains_single_atomic_sliding_window_ops() -> None:
    assert "ZREMRANGEBYSCORE" in SLIDING_WINDOW_LUA
    assert "ZCARD" in SLIDING_WINDOW_LUA
    assert "ZADD" in SLIDING_WINDOW_LUA
    assert "EXPIRE" in SLIDING_WINDOW_LUA


def test_idempotency_hash_is_canonical_and_order_independent() -> None:
    h1 = hash_request_payload({"a": 1, "b": 2})
    h2 = hash_request_payload({"b": 2, "a": 1})
    h3 = hash_request_payload({"a": 1, "b": 3})
    assert h1 == h2
    assert h1 != h3
    assert normalize_idempotency_key("  abc-123  ") == "abc-123"
    assert normalize_idempotency_key("   ") is None
    with pytest.raises(AppError) as exc:
        normalize_idempotency_key("x" * 129)
    assert exc.value.code == ErrorCode.VALIDATION_ERROR
