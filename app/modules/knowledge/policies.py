"""Pure authorization and quota policies for the Technical Knowledge Base."""

from __future__ import annotations

from app.core.errors import AppError, ErrorCode
from app.models.core import MemberRole


def can_manage_knowledge(role: MemberRole) -> bool:
    """Only MANAGER and ADMIN may upload or archive technical manuals."""
    return role in (MemberRole.MANAGER, MemberRole.ADMIN)


def require_manage_knowledge(role: MemberRole) -> None:
    if not can_manage_knowledge(role):
        raise AppError(
            code=ErrorCode.ACCESS_DENIED,
            message="Only Managers and Administrators may upload or archive technical manuals",
        )


def require_doc_quota(*, active_count: int, max_docs_per_org: int) -> None:
    if active_count >= max_docs_per_org:
        raise AppError(
            code=ErrorCode.QUOTA_EXCEEDED,
            message=(
                f"Maximum of {max_docs_per_org} active technical documents reached "
                "for this organization. Archive an unused document first."
            ),
        )
