"""Pure authorization and lifecycle policies for Fault Reports and Attachments."""

from __future__ import annotations

from app.core.errors import AppError, ErrorCode
from app.models.core import MemberRole
from app.models.domain import FaultStatus

MAX_ATTACHMENTS_PER_FAULT = 5


def can_write_faults(role: MemberRole) -> bool:
    """ENGINEER and MANAGER may create/edit/submit faults; ADMIN is strictly Read-only."""
    return role in (MemberRole.ENGINEER, MemberRole.MANAGER)


def require_write_faults(role: MemberRole) -> None:
    if not can_write_faults(role):
        raise AppError(
            code=ErrorCode.ACCESS_DENIED,
            message="Administrators have read-only access to fault reports and AI diagnosis",
        )


def require_draft_for_edit(status: FaultStatus) -> None:
    if status != FaultStatus.DRAFT:
        raise AppError(
            code=ErrorCode.CONFLICT,
            message="Only draft fault reports can be edited or have attachments modified",
        )


def require_attachment_slot(existing_count: int) -> None:
    if existing_count >= MAX_ATTACHMENTS_PER_FAULT:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message=f"Maximum of {MAX_ATTACHMENTS_PER_FAULT} attachments allowed per fault report",
        )


def has_minimum_fault_evidence(
    *,
    symptoms: str | None,
    has_any_reading: bool,
    attachment_count: int,
) -> bool:
    """PRD v2.0: submitted fault needs >=1 of symptoms, photo attachment, or valid reading."""
    has_symptoms = bool(symptoms and symptoms.strip())
    return has_symptoms or has_any_reading or attachment_count > 0
