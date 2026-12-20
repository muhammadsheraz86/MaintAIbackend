"""Unit tests for Faults & Knowledge Base permissions, readings validation, and OpenAPI."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.main import create_app
from app.models.core import MemberRole
from app.models.domain import FaultStatus
from app.modules.faults import policies as fault_policies
from app.modules.faults.schemas import OperatingParameters
from app.modules.knowledge import policies as knowledge_policies


@pytest.mark.parametrize(
    ("role", "can_write_faults", "can_manage_kb"),
    [
        (MemberRole.ENGINEER, True, False),
        (MemberRole.MANAGER, True, True),
        (MemberRole.ADMIN, False, True),
    ],
)
def test_faults_and_knowledge_permission_matrix(
    role: MemberRole,
    can_write_faults: bool,
    can_manage_kb: bool,
) -> None:
    assert fault_policies.can_write_faults(role) is can_write_faults
    assert knowledge_policies.can_manage_knowledge(role) is can_manage_kb

    if not can_write_faults:
        with pytest.raises(AppError) as exc_f:
            fault_policies.require_write_faults(role)
        assert exc_f.value.code == ErrorCode.ACCESS_DENIED
    if not can_manage_kb:
        with pytest.raises(AppError) as exc_k:
            knowledge_policies.require_manage_knowledge(role)
        assert exc_k.value.code == ErrorCode.ACCESS_DENIED


def test_operating_parameters_preserve_null_and_reject_impossible_values() -> None:
    empty = OperatingParameters()
    assert empty.temperature_c is None
    assert empty.pressure_bar is None
    assert empty.has_any_reading() is False

    partial = OperatingParameters(vibration_mm_s=7.6)
    assert partial.has_any_reading() is True
    assert partial.temperature_c is None  # never coerced to 0

    with pytest.raises(ValidationError):
        OperatingParameters(temperature_c=5000.0)
    with pytest.raises(ValidationError):
        OperatingParameters(pressure_bar=-1.0)
    with pytest.raises(ValidationError):
        OperatingParameters(rpm=250000.0)


def test_fault_evidence_draft_lock_and_attachment_limit() -> None:
    assert not fault_policies.has_minimum_fault_evidence(
        symptoms="   ", has_any_reading=False, attachment_count=0
    )
    assert fault_policies.has_minimum_fault_evidence(
        symptoms="Leak", has_any_reading=False, attachment_count=0
    )
    assert fault_policies.has_minimum_fault_evidence(
        symptoms=None, has_any_reading=True, attachment_count=0
    )
    assert fault_policies.has_minimum_fault_evidence(
        symptoms=None, has_any_reading=False, attachment_count=1
    )

    fault_policies.require_draft_for_edit(FaultStatus.DRAFT)
    for locked in (FaultStatus.SUBMITTED, FaultStatus.REVIEWED):
        with pytest.raises(AppError) as exc:
            fault_policies.require_draft_for_edit(locked)
        assert exc.value.code == ErrorCode.CONFLICT

    fault_policies.require_attachment_slot(4)
    with pytest.raises(AppError) as exc_cap:
        fault_policies.require_attachment_slot(5)
    assert exc_cap.value.code == ErrorCode.VALIDATION_ERROR


def test_knowledge_doc_quota() -> None:
    knowledge_policies.require_doc_quota(active_count=19, max_docs_per_org=20)
    with pytest.raises(AppError) as exc:
        knowledge_policies.require_doc_quota(active_count=20, max_docs_per_org=20)
    assert exc.value.code == ErrorCode.QUOTA_EXCEEDED


def test_phase3_openapi_operation_ids_are_unique() -> None:
    settings = Settings(_env_file=None, app_env="test")
    app = create_app(settings=settings)
    schema = app.openapi()
    ids: list[str] = []
    for path_item in schema["paths"].values():
        for op in path_item.values():
            if isinstance(op, dict) and "operationId" in op:
                ids.append(op["operationId"])

    expected = {
        "faults_list",
        "faults_create",
        "faults_get",
        "faults_update",
        "faults_upload_attachment",
        "faults_delete_attachment",
        "knowledge_documents_list",
        "knowledge_documents_upload",
        "knowledge_documents_get",
        "knowledge_documents_archive",
        "knowledge_search",
    }
    assert expected <= set(ids)
    assert len(ids) == len(set(ids))
