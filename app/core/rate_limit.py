"""Sliding-window rate limiter: single Lua script for Upstash Redis + in-memory fallback."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections import deque
from dataclasses import dataclass
from typing import Any, Protocol

from redis import asyncio as redis_async

from app.core.errors import AppError, ErrorCode
from app.core.logging import get_logger

logger = get_logger(__name__)

# Single atomic Lua script = 1 Redis command per rate-limit check (free-tier friendly).
SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]
local ttl_sec = tonumber(ARGV[5])

local clear_before = now - window_ms
redis.call('ZREMRANGEBYSCORE', key, '-inf', clear_before)
local count = redis.call('ZCARD', key)

if count < limit then
    redis.call('ZADD', key, now, member)
    redis.call('EXPIRE', key, ttl_sec)
    return {1, limit - count - 1}
else
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local retry_ms = window_ms
    if #oldest >= 2 then
        retry_ms = math.max(1000, (tonumber(oldest[2]) + window_ms) - now)
    end
    return {0, retry_ms}
end
"""


@dataclass(frozen=True, slots=True)
class RateLimitResult:
    allowed: bool
    remaining: int
    retry_after_seconds: int = 0


class RateLimiter(Protocol):
    """Protocol for sliding-window rate limiters."""

    async def check(self, key: str, limit: int, window_seconds: int) -> RateLimitResult: ...

    async def close(self) -> None: ...


class InMemoryRateLimiter:
    """Process-local sliding-window limiter used when REDIS_URL is unset."""

    def __init__(self, *, max_keys: int = 2048) -> None:
        self._buckets: dict[str, deque[float]] = {}
        self._bucket_windows: dict[str, int] = {}
        self._max_keys = max_keys
        self._lock = asyncio.Lock()

    def _prune_expired(self, now: float) -> None:
        expired_keys: list[str] = []
        for bkey, bucket in self._buckets.items():
            win = self._bucket_windows.get(bkey, 60)
            cutoff = now - win
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if not bucket:
                expired_keys.append(bkey)
        for bkey in expired_keys:
            self._buckets.pop(bkey, None)
            self._bucket_windows.pop(bkey, None)

    async def check(self, key: str, limit: int, window_seconds: int) -> RateLimitResult:
        now = time.monotonic()
        cutoff = now - window_seconds
        async with self._lock:
            if len(self._buckets) >= self._max_keys:
                self._prune_expired(now)
            bucket = self._buckets.setdefault(key, deque())
            self._bucket_windows[key] = window_seconds
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) < limit:
                bucket.append(now)
                return RateLimitResult(allowed=True, remaining=limit - len(bucket))
            retry_after = max(1, int((bucket[0] + window_seconds) - now) + 1)
            return RateLimitResult(allowed=False, remaining=0, retry_after_seconds=retry_after)

    async def close(self) -> None:
        self._buckets.clear()
        self._bucket_windows.clear()


class RedisLuaRateLimiter:
    """Upstash/Redis sliding-window rate limiter using a single registered Lua script."""

    def __init__(self, redis_url: str) -> None:
        self._client: Any = redis_async.Redis.from_url(
            redis_url,
            decode_responses=True,
            socket_timeout=2.0,
            socket_connect_timeout=2.0,
        )
        self._script: Any = self._client.register_script(SLIDING_WINDOW_LUA)
        self._fallback = InMemoryRateLimiter()

    async def check(self, key: str, limit: int, window_seconds: int) -> RateLimitResult:
        now_ms = int(time.time() * 1000)
        window_ms = window_seconds * 1000
        member = f"{now_ms}:{uuid.uuid4().hex[:8]}"
        ttl_sec = max(window_seconds + 5, 10)
        try:
            raw = await self._script(
                keys=[f"rl:{key}"],
                args=[now_ms, window_ms, limit, member, ttl_sec],
            )
            allowed = int(raw[0]) == 1
            second = int(raw[1])
            if allowed:
                return RateLimitResult(allowed=True, remaining=max(0, second))
            retry_sec = max(1, (second + 999) // 1000)
            return RateLimitResult(allowed=False, remaining=0, retry_after_seconds=retry_sec)
        except Exception as exc:
            logger.warning("redis_rate_limit_fallback", error=type(exc).__name__)
            return await self._fallback.check(key, limit, window_seconds)

    async def close(self) -> None:
        await self._fallback.close()
        await self._client.aclose()


def build_rate_limiter(redis_url: str) -> RateLimiter:
    """Instantiate Redis Lua limiter when REDIS_URL is configured, else in-memory."""
    if redis_url.strip():
        return RedisLuaRateLimiter(redis_url.strip())
    return InMemoryRateLimiter()


async def enforce_rate_limit(
    limiter: RateLimiter,
    *,
    key: str,
    limit: int,
    window_seconds: int,
) -> None:
    """Raise 429 RATE_LIMITED when sliding-window limit is exceeded."""
    result = await limiter.check(key=key, limit=limit, window_seconds=window_seconds)
    if not result.allowed:
        raise AppError(
            code=ErrorCode.RATE_LIMITED,
            message="Too many requests. Please slow down and retry.",
            headers={"Retry-After": str(result.retry_after_seconds)},
        )
