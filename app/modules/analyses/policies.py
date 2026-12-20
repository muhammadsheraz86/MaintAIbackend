"""Pure authorization and validation policies for AI analyses."""

from __future__ import annotations

from app.core.errors import AppError, ErrorCode
from app.models.core import MemberRole


def can_run_or_review_analysis(role: MemberRole) -> bool:
    """ENGINEER and MANAGER may run/retry/review/check/chat; ADMIN is strictly Read-only."""
    return role in (MemberRole.ENGINEER, MemberRole.MANAGER)


def require_run_or_review(role: MemberRole) -> None:
    if not can_run_or_review_analysis(role):
        raise AppError(
            code=ErrorCode.ACCESS_DENIED,
            message="Administrators have read-only access to AI analyses",
        )


def require_daily_quota(*, used_today: int, daily_limit: int) -> None:
    if used_today >= daily_limit:
        raise AppError(
            code=ErrorCode.QUOTA_EXCEEDED,
            message=(
                f"Daily organization AI analysis limit ({daily_limit}) reached. "
                "Try again tomorrow or contact your administrator."
            ),
        )


def validate_review_evidence(
    *,
    verified_finding: str | None,
    verified_evidence: str | None,
) -> None:
    """PRD v2.0: verified_finding requires concrete engineer verified_evidence."""
    has_finding = bool(verified_finding and verified_finding.strip())
    has_evidence = bool(verified_evidence and verified_evidence.strip())
    if has_finding and not has_evidence:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="verified_evidence is required whenever verified_finding is provided",
        )
