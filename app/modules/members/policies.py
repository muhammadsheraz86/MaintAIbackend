"""Pure authorization and safeguard policy functions for member management."""

from __future__ import annotations

import uuid

from app.core.errors import AppError, ErrorCode
from app.models.core import MemberRole, MemberStatus


def can_manage_members(role: MemberRole) -> bool:
    """Only ADMIN may invite members, change roles, revoke access, or read access logs."""
    return role == MemberRole.ADMIN


def require_admin(role: MemberRole) -> None:
    """Raise 403 ACCESS_DENIED if actor is not ADMIN."""
    if not can_manage_members(role):
        raise AppError(
            code=ErrorCode.ACCESS_DENIED,
            message="Administrator access is required for this action",
        )


def check_last_admin_safeguard(
    *,
    active_admin_count: int,
    target_role: MemberRole,
    target_status: MemberStatus,
    new_role: MemberRole | None = None,
    revoking: bool = False,
) -> None:
    """Block revoking or demoting the last active ADMIN in an organization."""
    if target_status != MemberStatus.ACTIVE or target_role != MemberRole.ADMIN:
        return
    is_losing_admin = revoking or (new_role is not None and new_role != MemberRole.ADMIN)
    if is_losing_admin and active_admin_count <= 1:
        raise AppError(
            code=ErrorCode.CONFLICT,
            message="Cannot revoke or demote the last active administrator",
            details={"reason": "last_active_admin"},
        )


def check_active_work_safeguard(
    *,
    target_role: MemberRole,
    new_role: MemberRole | None,
    revoking: bool,
    incomplete_pm_ids: list[uuid.UUID],
    non_terminal_wo_ids: list[uuid.UUID],
) -> None:
    """Block revoking or removing ENGINEER role when active PMs/WOs are owned by the member."""
    loses_engineer_role = revoking or (
        target_role == MemberRole.ENGINEER
        and new_role is not None
        and new_role != MemberRole.ENGINEER
    )
    if not loses_engineer_role:
        return
    if incomplete_pm_ids or non_terminal_wo_ids:
        raise AppError(
            code=ErrorCode.CONFLICT,
            message=(
                "Cannot change role or revoke access while the member owns "
                "incomplete inspections or non-terminal work orders"
            ),
            details={
                "reason": "active_assignments",
                "incomplete_pm_ids": [str(i) for i in incomplete_pm_ids],
                "non_terminal_work_order_ids": [str(i) for i in non_terminal_wo_ids],
            },
        )
