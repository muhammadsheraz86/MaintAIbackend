"""Injectable Clock protocol and organization IANA timezone helpers."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class Clock(Protocol):
    """Protocol for obtaining the current UTC timestamp."""

    def now_utc(self) -> datetime:
        """Return timezone-aware UTC datetime."""
        ...


class SystemClock:
    """Production clock backed by system UTC time."""

    def now_utc(self) -> datetime:
        return datetime.now(tz=UTC)


class FakeClock:
    """Deterministic clock for unit and integration testing."""

    def __init__(self, current: datetime) -> None:
        if current.tzinfo is None:
            current = current.replace(tzinfo=UTC)
        self._current = current.astimezone(UTC)

    def now_utc(self) -> datetime:
        return self._current

    def set(self, new_time: datetime) -> None:
        if new_time.tzinfo is None:
            new_time = new_time.replace(tzinfo=UTC)
        self._current = new_time.astimezone(UTC)


def validate_iana_timezone(tz_name: str) -> str:
    """Validate and return a canonical IANA timezone string."""
    cleaned = tz_name.strip()
    if not cleaned:
        raise ValueError("Timezone cannot be empty")
    try:
        ZoneInfo(cleaned)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Invalid IANA timezone: {cleaned}") from exc
    return cleaned


def to_org_date(dt: datetime, tz_name: str) -> date:
    """Convert a timezone-aware datetime to the organization's local calendar date."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(ZoneInfo(tz_name)).date()


def org_today(clock: Clock, tz_name: str) -> date:
    """Return 'today' in the organization's IANA timezone."""
    return to_org_date(clock.now_utc(), tz_name)
