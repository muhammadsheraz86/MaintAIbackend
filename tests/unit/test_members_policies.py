"""Unit tests for members authorization & safeguards policies."""

from __future__ import annotations

import uuid

import pytest

from app.core.errors import AppError, ErrorCode
from app.models.core import MemberRole, MemberStatus
from app.modules.members import policies


@pytest.mark.parametrize(
    ("role", "expected"),
    [
        (MemberRole.ADMIN, True),
        (MemberRole.MANAGER, False),
        (MemberRole.ENGINEER, False),
    ],
)
def test_can_manage_members(role: MemberRole, expected: bool) -> None:
    assert policies.can_manage_members(role) is expected
    if expected:
        policies.require_admin(role)
    else:
        with pytest.raises(AppError) as exc:
            policies.require_admin(role)
        assert exc.value.code == ErrorCode.ACCESS_DENIED


def test_last_admin_safeguard_blocks_revoke_and_demote() -> None:
    with pytest.raises(AppError) as exc_rev:
        policies.check_last_admin_safeguard(
            active_admin_count=1,
            target_role=MemberRole.ADMIN,
            target_status=MemberStatus.ACTIVE,
            revoking=True,
        )
    assert exc_rev.value.code == ErrorCode.CONFLICT

    with pytest.raises(AppError) as exc_dem:
        policies.check_last_admin_safeguard(
            active_admin_count=1,
            target_role=MemberRole.ADMIN,
            target_status=MemberStatus.ACTIVE,
            new_role=MemberRole.MANAGER,
        )
    assert exc_dem.value.code == ErrorCode.CONFLICT

    # Allowed when 2+ active admins exist
    policies.check_last_admin_safeguard(
        active_admin_count=2,
        target_role=MemberRole.ADMIN,
        target_status=MemberStatus.ACTIVE,
        new_role=MemberRole.MANAGER,
    )
    policies.check_last_admin_safeguard(
        active_admin_count=2,
        target_role=MemberRole.ADMIN,
        target_status=MemberStatus.ACTIVE,
        revoking=True,
    )


def test_active_work_safeguard_blocks_with_ids() -> None:
    pm_id = uuid.uuid4()
    wo_id = uuid.uuid4()

    with pytest.raises(AppError) as exc:
        policies.check_active_work_safeguard(
            target_role=MemberRole.ENGINEER,
            new_role=MemberRole.MANAGER,
            revoking=False,
            incomplete_pm_ids=[pm_id],
            non_terminal_wo_ids=[wo_id],
        )
    assert exc.value.code == ErrorCode.CONFLICT
    assert exc.value.details is not None
    assert str(pm_id) in exc.value.details["incomplete_pm_ids"]
    assert str(wo_id) in exc.value.details["non_terminal_work_order_ids"]

    # Allowed if no active work
    policies.check_active_work_safeguard(
        target_role=MemberRole.ENGINEER,
        new_role=None,
        revoking=True,
        incomplete_pm_ids=[],
        non_terminal_wo_ids=[],
    )
