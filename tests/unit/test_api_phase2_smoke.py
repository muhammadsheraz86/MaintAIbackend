"""Smoke tests verifying Phase 2 OpenAPI operation IDs and signed URL helper."""

from __future__ import annotations

import uuid

from app.core.config import Settings
from app.main import create_app
from app.platform.storage import infer_image_ext_from_public_id
from tests.fakes import FakeStorage


def test_phase2_openapi_operation_ids_are_unique_and_complete() -> None:
    settings = Settings(_env_file=None, app_env="test")
    app = create_app(settings=settings)
    schema = app.openapi()
    operation_ids: list[str] = []
    for path_item in schema["paths"].values():
        for op in path_item.values():
            if isinstance(op, dict) and "operationId" in op:
                operation_ids.append(op["operationId"])

    expected = {
        "profile_get",
        "profile_update",
        "profile_upload_avatar",
        "company_get",
        "company_update",
        "company_upload_logo",
        "equipment_list",
        "equipment_create",
        "equipment_get",
        "equipment_update",
        "equipment_archive",
        "equipment_upload_photo",
    }
    assert expected <= set(operation_ids)
    assert len(operation_ids) == len(set(operation_ids))


async def test_fake_storage_and_ext_inference() -> None:
    storage = FakeStorage()
    org_id = uuid.uuid4()
    stored = await storage.upload_bytes(
        organization_id=org_id,
        folder="equipment",
        object_id="p101",
        data=b"bytes",
        file_ext="png",
    )
    assert stored.public_id == f"org/{org_id}/equipment/p101"
    url = storage.get_signed_url(f"{stored.public_id}.png", file_ext="png")
    assert url is not None and "ttl=900" in url
    assert infer_image_ext_from_public_id(f"{stored.public_id}.png") == "png"
    assert infer_image_ext_from_public_id(stored.public_id) == "jpg"
