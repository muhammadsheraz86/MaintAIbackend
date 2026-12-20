"""Unit tests for Analytics theme helper and complete v2.1 OpenAPI route surface."""

from __future__ import annotations

from app.core.config import Settings
from app.main import create_app
from app.modules.analytics.service import _derive_fault_theme, _pct


def test_analytics_helpers() -> None:
    assert _pct(0, 0) == 0.0
    assert _pct(1, 4) == 25.0
    assert _derive_fault_theme("Possible seal wear", "Ignored symptoms") == "Possible seal wear"
    assert (
        _derive_fault_theme(None, "excessive vibration and bearing noise. Other text")
        == "Excessive vibration and bearing noise"
    )
    assert _derive_fault_theme(None, None) == "Unspecified fault"


def test_complete_v21_openapi_route_surface_and_unique_operation_ids() -> None:
    settings = Settings(_env_file=None, app_env="test")
    app = create_app(settings=settings)
    schema = app.openapi()

    operation_ids: list[str] = []
    for path_item in schema["paths"].values():
        for op in path_item.values():
            if isinstance(op, dict) and "operationId" in op:
                operation_ids.append(op["operationId"])

    required_all = {
        "healthz",
        "readyz",
        "workspace_provision",
        "profile_get",
        "profile_update",
        "profile_upload_avatar",
        "company_get",
        "company_update",
        "company_upload_logo",
        "members_list",
        "members_invite",
        "members_change_role",
        "members_revoke",
        "members_activity_list",
        "equipment_list",
        "equipment_create",
        "equipment_get",
        "equipment_update",
        "equipment_archive",
        "equipment_upload_photo",
        "knowledge_documents_list",
        "knowledge_documents_upload",
        "knowledge_documents_get",
        "knowledge_documents_archive",
        "knowledge_search",
        "faults_list",
        "faults_create",
        "faults_get",
        "faults_update",
        "faults_upload_attachment",
        "faults_delete_attachment",
        "analyses_run",
        "analyses_get",
        "analyses_stream",
        "analyses_review",
        "analyses_update_step",
        "analyses_messages_list",
        "analyses_messages_create",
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
        "dashboard_get",
        "dashboard_alerts_get",
        "analytics_overview",
        "global_search",
    }
    assert required_all <= set(operation_ids)
    assert len(operation_ids) == len(set(operation_ids))
