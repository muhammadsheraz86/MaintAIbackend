"""Exhaustive unit tests for PM status/RBAC, WO state machine, numbering, and Phase 5 OpenAPI."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.main import create_app
from app.models.core import MemberRole
from app.models.domain import WorkOrderStatus
from app.modules.maintenance import policies as pm_policies
from app.modules.maintenance.policies import PMDerivedStatus, derive_pm_status
from app.modules.maintenance.schemas import PMCreateRequest
from app.modules.work_orders import policies as wo_policies
from app.modules.work_orders.policies import TRANSITION_TABLE, WOAction, format_work_order_no
from app.modules.work_orders.schemas import WOCreateRequest, WOTransitionRequest


def test_pm_derived_status_timezone_rules() -> None:
    today = date(2026, 12, 19)
    now = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)

    # T07: +6 days -> Scheduled, +1 day -> Due Soon, today -> Due Date, -3 days -> Due Date (past 3)
    assert derive_pm_status(
        due_date=date(2026, 12, 25), completed_at=None, org_today_date=today
    ) == (
        PMDerivedStatus.SCHEDULED,
        0,
    )
    assert derive_pm_status(
        due_date=date(2026, 12, 20), completed_at=None, org_today_date=today
    ) == (
        PMDerivedStatus.DUE_SOON,
        0,
    )
    assert derive_pm_status(
        due_date=date(2026, 12, 19), completed_at=None, org_today_date=today
    ) == (
        PMDerivedStatus.DUE_DATE,
        0,
    )
    assert derive_pm_status(
        due_date=date(2026, 12, 16), completed_at=None, org_today_date=today
    ) == (
        PMDerivedStatus.DUE_DATE,
        3,
    )
    # Completed overrides any date including past due
    assert derive_pm_status(
        due_date=date(2026, 12, 10), completed_at=now, org_today_date=today
    ) == (
        PMDerivedStatus.COMPLETED,
        0,
    )


def test_pm_permissions_and_past_date_guard() -> None:
    assert pm_policies.can_create_pm(MemberRole.ENGINEER) is True
    assert pm_policies.can_create_pm(MemberRole.MANAGER) is False
    assert pm_policies.can_create_pm(MemberRole.ADMIN) is False

    owner = uuid.uuid4()
    other = uuid.uuid4()
    pm_policies.require_pm_completion_owner(
        actor_role=MemberRole.ENGINEER,
        actor_user_id=owner,
        owner_engineer_id=owner,
        completed_at=None,
    )
    with pytest.raises(AppError) as exc_other:
        pm_policies.require_pm_completion_owner(
            actor_role=MemberRole.ENGINEER,
            actor_user_id=other,
            owner_engineer_id=owner,
            completed_at=None,
        )
    assert exc_other.value.code == ErrorCode.ACCESS_DENIED

    with pytest.raises(AppError) as exc_dup:
        pm_policies.require_pm_completion_owner(
            actor_role=MemberRole.ENGINEER,
            actor_user_id=owner,
            owner_engineer_id=owner,
            completed_at=datetime.now(tz=UTC),
        )
    assert exc_dup.value.code == ErrorCode.CONFLICT

    with pytest.raises(AppError) as exc_past:
        pm_policies.validate_due_date_not_past(
            due_date=date(2026, 12, 18), org_today_date=date(2026, 12, 19)
        )
    assert exc_past.value.code == ErrorCode.VALIDATION_ERROR


def test_wo_sequence_formatting() -> None:
    assert format_work_order_no(1) == "WO-001"
    assert format_work_order_no(42) == "WO-042"
    assert format_work_order_no(999) == "WO-999"
    assert format_work_order_no(1000) == "WO-1000"
    with pytest.raises(ValueError):
        format_work_order_no(0)


def test_wo_state_machine_exhaustive_valid_and_invalid() -> None:
    eng = uuid.uuid4()
    other_eng = uuid.uuid4()

    # Check EVERY (status, action) pair against TRANSITION_TABLE
    for status in WorkOrderStatus:
        for action in WOAction:
            expected = TRANSITION_TABLE.get((status, action))
            if expected is not None:
                actual = wo_policies.resolve_engineer_transition(
                    actor_role=MemberRole.ENGINEER,
                    actor_user_id=eng,
                    assignee_id=eng,
                    current_status=status,
                    action=action,
                )
                assert actual == expected
            else:
                with pytest.raises(AppError) as exc:
                    wo_policies.resolve_engineer_transition(
                        actor_role=MemberRole.ENGINEER,
                        actor_user_id=eng,
                        assignee_id=eng,
                        current_status=status,
                        action=action,
                    )
                assert exc.value.code == ErrorCode.INVALID_TRANSITION

    # Wrong engineer, Manager, and Admin are denied even on valid transitions
    for role, uid in [
        (MemberRole.ENGINEER, other_eng),
        (MemberRole.MANAGER, eng),
        (MemberRole.ADMIN, eng),
    ]:
        with pytest.raises(AppError) as exc_role:
            wo_policies.resolve_engineer_transition(
                actor_role=role,
                actor_user_id=uid,
                assignee_id=eng,
                current_status=WorkOrderStatus.ASSIGNED,
                action=WOAction.START,
            )
        assert exc_role.value.code == ErrorCode.ACCESS_DENIED


def test_wo_approve_edit_cancel_and_version_lock_policies() -> None:
    eng = uuid.uuid4()

    # ADMIN is NEVER an approver or canceller
    for non_mgr in (MemberRole.ENGINEER, MemberRole.ADMIN):
        with pytest.raises(AppError) as exc_app:
            wo_policies.check_approve_assign(
                actor_role=non_mgr, current_status=WorkOrderStatus.PENDING_APPROVAL
            )
        assert exc_app.value.code == ErrorCode.ACCESS_DENIED
        with pytest.raises(AppError) as exc_can:
            wo_policies.check_cancel_wo(
                actor_role=non_mgr, current_status=WorkOrderStatus.PENDING_APPROVAL
            )
        assert exc_can.value.code == ErrorCode.ACCESS_DENIED

    wo_policies.check_approve_assign(
        actor_role=MemberRole.MANAGER, current_status=WorkOrderStatus.PENDING_APPROVAL
    )
    wo_policies.check_cancel_wo(
        actor_role=MemberRole.MANAGER, current_status=WorkOrderStatus.IN_PROGRESS
    )
    for term in (WorkOrderStatus.COMPLETED, WorkOrderStatus.CANCELLED):
        with pytest.raises(AppError) as exc_term:
            wo_policies.check_cancel_wo(actor_role=MemberRole.MANAGER, current_status=term)
        assert exc_term.value.code == ErrorCode.INVALID_TRANSITION

    # Edit allowed ONLY while IN_PROGRESS by assigned engineer
    wo_policies.check_edit_wo(
        actor_role=MemberRole.ENGINEER,
        actor_user_id=eng,
        assignee_id=eng,
        current_status=WorkOrderStatus.IN_PROGRESS,
    )
    for locked in (
        WorkOrderStatus.PENDING_APPROVAL,
        WorkOrderStatus.ASSIGNED,
        WorkOrderStatus.WAITING_FOR_PARTS,
        WorkOrderStatus.COMPLETED,
        WorkOrderStatus.CANCELLED,
    ):
        with pytest.raises(AppError) as exc_edit:
            wo_policies.check_edit_wo(
                actor_role=MemberRole.ENGINEER,
                actor_user_id=eng,
                assignee_id=eng,
                current_status=locked,
            )
        assert exc_edit.value.code == ErrorCode.INVALID_TRANSITION

    with pytest.raises(AppError) as exc_ver:
        wo_policies.require_version_match(expected_version=1, actual_version=2)
    assert exc_ver.value.code == ErrorCode.CONFLICT


def test_anti_scope_creep_schemas_and_phase5_openapi() -> None:
    eq_id = uuid.uuid4()
    with pytest.raises(ValidationError):
        PMCreateRequest.model_validate(
            {"equipment_id": str(eq_id), "due_date": "2026-12-25", "recurrence": "monthly"}
        )
    with pytest.raises(ValidationError):
        WOCreateRequest.model_validate(
            {
                "equipment_id": str(eq_id),
                "priority": "High",
                "issue": "Fix pump",
                "due_date": "2026-12-25",
            }
        )
    with pytest.raises(ValidationError):
        WOTransitionRequest.model_validate(
            {"action": "complete", "version": 1, "downtime_hours": -2}
        )

    settings = Settings(_env_file=None, app_env="test")
    app = create_app(settings=settings)
    schema = app.openapi()
    ids: list[str] = []
    for path_item in schema["paths"].values():
        for op in path_item.values():
            if isinstance(op, dict) and "operationId" in op:
                ids.append(op["operationId"])

    expected = {
        "maintenance_list",
        "maintenance_create",
        "maintenance_complete",
        "work_orders_list",
        "work_orders_create",
        "work_orders_get",
        "work_orders_approve_assign",
        "work_orders_transition",
        "work_orders_update",
        "work_orders_cancel",
        "notifications_list",
        "notifications_unread_count",
        "notifications_mark_read",
        "notifications_mark_all_read",
    }
    assert expected <= set(ids)
    assert len(ids) == len(set(ids))
