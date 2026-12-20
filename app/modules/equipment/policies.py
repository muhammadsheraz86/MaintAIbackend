"""Pure authorization and archive-guard policies for Equipment Register."""

from __future__ import annotations

import uuid

from app.core.errors import AppError, ErrorCode
from app.models.core import MemberRole


def can_write_equipment(role: MemberRole) -> bool:
    """All three active roles may register/edit equipment and upload photos."""
    return role in (MemberRole.ENGINEER, MemberRole.MANAGER, MemberRole.ADMIN)


def can_archive_equipment(role: MemberRole) -> bool:
    """Only MANAGER and ADMIN may archive equipment."""
    return role in (MemberRole.MANAGER, MemberRole.ADMIN)


def require_write_equipment(role: MemberRole) -> None:
    if not can_write_equipment(role):
        raise AppError(
            code=ErrorCode.ACCESS_DENIED,
            message="You do not have permission to modify equipment",
        )


def require_archive_equipment(role: MemberRole) -> None:
    if not can_archive_equipment(role):
        raise AppError(
            code=ErrorCode.ACCESS_DENIED,
            message="Only Managers and Administrators may archive equipment",
        )


def check_archive_dependencies(
    *,
    incomplete_pm_ids: list[uuid.UUID],
    non_terminal_wo_ids: list[uuid.UUID],
) -> None:
    """Block archiving when incomplete PM schedules or non-terminal Work Orders reference asset."""
    if incomplete_pm_ids or non_terminal_wo_ids:
        raise AppError(
            code=ErrorCode.CONFLICT,
            message=(
                "Cannot archive equipment while incomplete inspections or "
                "non-terminal work orders depend on it"
            ),
            details={
                "reason": "active_dependencies",
                "incomplete_pm_ids": [str(i) for i in incomplete_pm_ids],
                "non_terminal_work_order_ids": [str(i) for i in non_terminal_wo_ids],
            },
        )
