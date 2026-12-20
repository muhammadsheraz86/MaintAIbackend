"""Pure table-driven Work Order state machine, numbering formatter, and RBAC policies."""

from __future__ import annotations

import uuid
from enum import StrEnum

from app.core.errors import AppError, ErrorCode
from app.models.core import MemberRole
from app.models.domain import WorkOrderStatus


class WOAction(StrEnum):
    START = "start"
    WAIT_FOR_PARTS = "wait_for_parts"
    RESUME = "resume"
    COMPLETE = "complete"


TERMINAL_WO_STATUSES: frozenset[WorkOrderStatus] = frozenset(
    {WorkOrderStatus.COMPLETED, WorkOrderStatus.CANCELLED}
)

OPEN_WO_STATUSES: tuple[str, ...] = (
    WorkOrderStatus.PENDING_APPROVAL.value,
    WorkOrderStatus.ASSIGNED.value,
    WorkOrderStatus.IN_PROGRESS.value,
    WorkOrderStatus.WAITING_FOR_PARTS.value,
)

# Exhaustive table-driven transition map for assigned engineer actions.
TRANSITION_TABLE: dict[tuple[WorkOrderStatus, WOAction], WorkOrderStatus] = {
    (WorkOrderStatus.ASSIGNED, WOAction.START): WorkOrderStatus.IN_PROGRESS,
    (WorkOrderStatus.IN_PROGRESS, WOAction.WAIT_FOR_PARTS): WorkOrderStatus.WAITING_FOR_PARTS,
    (WorkOrderStatus.WAITING_FOR_PARTS, WOAction.RESUME): WorkOrderStatus.IN_PROGRESS,
    (WorkOrderStatus.IN_PROGRESS, WOAction.COMPLETE): WorkOrderStatus.COMPLETED,
}


def format_work_order_no(seq: int) -> str:
    """Format sequential integer as WO-001 (expands cleanly past 999 to WO-1000)."""
    if seq < 1:
        raise ValueError("Work order sequence number must be >= 1")
    return f"WO-{seq:03d}"


def require_create_wo(role: MemberRole) -> None:
    if role != MemberRole.ENGINEER:
        raise AppError(
            code=ErrorCode.ACCESS_DENIED,
            message="Only Maintenance Engineers may create work orders",
        )


def require_manager_only(role: MemberRole, action_label: str) -> None:
    """ADMIN is NEVER an approver or substitute manager."""
    if role != MemberRole.MANAGER:
        raise AppError(
            code=ErrorCode.ACCESS_DENIED,
            message=f"Only the Maintenance Manager may {action_label}",
        )


def require_version_match(*, expected_version: int, actual_version: int) -> None:
    if expected_version != actual_version:
        raise AppError(
            code=ErrorCode.CONFLICT,
            message="Work order was modified by another request. Refresh and retry.",
            details={
                "reason": "stale_version",
                "expected_version": expected_version,
                "current_version": actual_version,
            },
        )


def check_approve_assign(*, actor_role: MemberRole, current_status: WorkOrderStatus) -> None:
    require_manager_only(actor_role, "approve and assign work orders")
    if current_status != WorkOrderStatus.PENDING_APPROVAL:
        raise AppError(
            code=ErrorCode.INVALID_TRANSITION,
            message=f"Cannot approve work order in status '{current_status.value}'",
        )


def resolve_engineer_transition(
    *,
    actor_role: MemberRole,
    actor_user_id: uuid.UUID,
    assignee_id: uuid.UUID | None,
    current_status: WorkOrderStatus,
    action: WOAction,
) -> WorkOrderStatus:
    """Validate ownership + current state and return the next WorkOrderStatus."""
    if actor_role != MemberRole.ENGINEER or assignee_id is None or actor_user_id != assignee_id:
        raise AppError(
            code=ErrorCode.ACCESS_DENIED,
            message="Only the assigned engineer may progress this work order",
        )
    if current_status in TERMINAL_WO_STATUSES:
        raise AppError(
            code=ErrorCode.INVALID_TRANSITION,
            message=f"Work order in terminal status '{current_status.value}' is read-only",
        )
    next_status = TRANSITION_TABLE.get((current_status, action))
    if next_status is None:
        raise AppError(
            code=ErrorCode.INVALID_TRANSITION,
            message=(
                f"Action '{action.value}' is not permitted from status '{current_status.value}'"
            ),
        )
    return next_status


def check_edit_wo(
    *,
    actor_role: MemberRole,
    actor_user_id: uuid.UUID,
    assignee_id: uuid.UUID | None,
    current_status: WorkOrderStatus,
) -> None:
    """Only assigned ENGINEER may edit issue/priority, and ONLY while IN_PROGRESS."""
    if actor_role != MemberRole.ENGINEER or assignee_id is None or actor_user_id != assignee_id:
        raise AppError(
            code=ErrorCode.ACCESS_DENIED,
            message="Only the assigned engineer may edit this work order",
        )
    if current_status != WorkOrderStatus.IN_PROGRESS:
        raise AppError(
            code=ErrorCode.INVALID_TRANSITION,
            message="Work orders can only be edited while IN_PROGRESS",
        )


def check_cancel_wo(*, actor_role: MemberRole, current_status: WorkOrderStatus) -> None:
    require_manager_only(actor_role, "cancel work orders")
    if current_status in TERMINAL_WO_STATUSES:
        raise AppError(
            code=ErrorCode.INVALID_TRANSITION,
            message=f"Cannot cancel work order in terminal status '{current_status.value}'",
        )
