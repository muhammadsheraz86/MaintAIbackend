"""Unit tests for Equipment permissions, archive dependency guard, and schema strictness."""

from __future__ import annotations

import uuid

import pytest
from pydantic import ValidationError

from app.core.errors import AppError, ErrorCode
from app.models.core import MemberRole
from app.models.domain import Department, EquipmentCategory
from app.modules.equipment import policies
from app.modules.equipment.schemas import EquipmentCreateRequest
from app.modules.profile.schemas import UpdateProfileRequest


@pytest.mark.parametrize(
    ("role", "can_write", "can_archive"),
    [
        (MemberRole.ENGINEER, True, False),
        (MemberRole.MANAGER, True, True),
        (MemberRole.ADMIN, True, True),
    ],
)
def test_equipment_permission_matrix(role: MemberRole, can_write: bool, can_archive: bool) -> None:
    assert policies.can_write_equipment(role) is can_write
    assert policies.can_archive_equipment(role) is can_archive
    if not can_archive:
        with pytest.raises(AppError) as exc:
            policies.require_archive_equipment(role)
        assert exc.value.code == ErrorCode.ACCESS_DENIED


def test_archive_dependency_guard_reports_blocking_ids() -> None:
    pm_id = uuid.uuid4()
    wo_id = uuid.uuid4()
    with pytest.raises(AppError) as exc:
        policies.check_archive_dependencies(
            incomplete_pm_ids=[pm_id],
            non_terminal_wo_ids=[wo_id],
        )
    assert exc.value.code == ErrorCode.CONFLICT
    assert exc.value.details is not None
    assert str(pm_id) in exc.value.details["incomplete_pm_ids"]
    assert str(wo_id) in exc.value.details["non_terminal_work_order_ids"]

    # Clean when no dependencies
    policies.check_archive_dependencies(incomplete_pm_ids=[], non_terminal_wo_ids=[])


def test_equipment_schema_rejects_removed_fields_and_invalid_enums() -> None:
    valid = EquipmentCreateRequest(
        equipment_code="  P-101  ",
        name="  Process Water Pump ",
        category=EquipmentCategory.CENTRIFUGAL_PUMP,
        department=Department.UTILITIES,
    )
    assert valid.equipment_code == "P-101"
    assert valid.name == "Process Water Pump"

    # Anti-scope-creep: manufacturer/model/serial/location/specs rejected (extra="forbid")
    with pytest.raises(ValidationError):
        EquipmentCreateRequest.model_validate(
            {
                "equipment_code": "P-102",
                "name": "Pump 2",
                "category": "Centrifugal Pump",
                "department": "Utilities",
                "manufacturer": "Grundfos",
            }
        )

    # Invalid department rejected
    with pytest.raises(ValidationError):
        EquipmentCreateRequest.model_validate(
            {
                "equipment_code": "P-103",
                "name": "Pump 3",
                "category": "Centrifugal Pump",
                "department": "Warehouse",
            }
        )


def test_profile_schema_rejects_role_and_email_mutation() -> None:
    with pytest.raises(ValidationError):
        UpdateProfileRequest.model_validate({"full_name": "Test User", "role": "ADMIN"})
    with pytest.raises(ValidationError):
        UpdateProfileRequest.model_validate({"email": "hacked@example.com"})
