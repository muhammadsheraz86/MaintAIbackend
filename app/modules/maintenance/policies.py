"""Pure policies and status derivation rules for Preventive Maintenance."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from enum import StrEnum

from app.core.errors import AppError, ErrorCode
from app.models.core import MemberRole


class PMDerivedStatus(StrEnum):
    SCHEDULED = "Scheduled"
    DUE_SOON = "Due Soon"
    DUE_DATE = "Due Date"
    COMPLETED = "Completed"


def can_create_pm(role: MemberRole) -> bool:
    """Only ENGINEER may create PM inspection schedules (always self-assigned)."""
    return role == MemberRole.ENGINEER


def require_create_pm(role: MemberRole) -> None:
    if not can_create_pm(role):
        raise AppError(
            code=ErrorCode.ACCESS_DENIED,
            message="Only Maintenance Engineers may create preventive maintenance schedules",
        )


def require_pm_completion_owner(
    *,
    actor_role: MemberRole,
    actor_user_id: uuid.UUID,
    owner_engineer_id: uuid.UUID,
    completed_at: datetime | None,
) -> None:
    """Only the owning ENGINEER may complete an incomplete PM schedule once."""
    if actor_role != MemberRole.ENGINEER or actor_user_id != owner_engineer_id:
        raise AppError(
            code=ErrorCode.ACCESS_DENIED,
            message="Only the assigned engineer may complete this inspection schedule",
        )
    if completed_at is not None:
        raise AppError(
            code=ErrorCode.CONFLICT,
            message="This preventive maintenance inspection is already completed",
        )


def validate_due_date_not_past(*, due_date: date, org_today_date: date) -> None:
    """Reject PM schedules in the past relative to the organization's local calendar date."""
    if due_date < org_today_date:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="Inspection due_date cannot be in the past",
        )


def derive_pm_status(
    *,
    due_date: date,
    completed_at: datetime | None,
    org_today_date: date,
) -> tuple[PMDerivedStatus, int]:
    """Mirror of the SQL CASE expression for deterministic unit tests."""
    if completed_at is not None:
        return PMDerivedStatus.COMPLETED, 0
    if due_date <= org_today_date:
        return PMDerivedStatus.DUE_DATE, max(0, (org_today_date - due_date).days)
    if due_date == org_today_date + timedelta(days=1):
        return PMDerivedStatus.DUE_SOON, 0
    return PMDerivedStatus.SCHEDULED, 0
