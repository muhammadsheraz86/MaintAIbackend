"""Real Postgres RLS integration tests for Phase 2: Equipment, Profile, Company (T02, T03)."""

from __future__ import annotations

import io
import uuid

import pytest
from httpx import AsyncClient
from PIL import Image

from tests.fakes import FakeClerkClient, FakeTokenVerifier

pytestmark = pytest.mark.integration


def _auth(token: str, org_id: str | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {token}"}
    if org_id is not None:
        headers["X-Organization-Id"] = org_id
    return headers


def _png_bytes() -> bytes:
    img = Image.new("RGB", (64, 64), color=(10, 80, 160))
    buf = io.BytesIO()
    try:
        img.save(buf, format="PNG")
        return buf.getvalue()
    finally:
        img.close()
        buf.close()


async def test_t02_t03_equipment_crud_duplicate_cross_tenant_and_archive(
    test_app_context: tuple[AsyncClient, FakeTokenVerifier, FakeClerkClient],
) -> None:
    client, verifier, clerk = test_app_context
    suffix = uuid.uuid4().hex[:8]

    # Provision Org A + Org B
    verifier.register(f"tok_a_{suffix}", clerk_user_id=f"c_a_{suffix}")
    clerk.register_user(
        clerk_user_id=f"c_a_{suffix}",
        email=f"a_{suffix}@example.com",
        full_name="Admin A",
    )
    org_a = (
        await client.post(
            "/api/v1/workspace/provision",
            json={"name": f"Plant A {suffix}", "industry": "Chem", "timezone": "Asia/Karachi"},
            headers=_auth(f"tok_a_{suffix}"),
        )
    ).json()["organization_id"]

    verifier.register(f"tok_b_{suffix}", clerk_user_id=f"c_b_{suffix}")
    clerk.register_user(
        clerk_user_id=f"c_b_{suffix}",
        email=f"b_{suffix}@example.com",
        full_name="Admin B",
    )
    org_b = (
        await client.post(
            "/api/v1/workspace/provision",
            json={"name": f"Plant B {suffix}", "industry": "Power", "timezone": "UTC"},
            headers=_auth(f"tok_b_{suffix}"),
        )
    ).json()["organization_id"]

    # Create valid equipment in Org A
    r_create = await client.post(
        "/api/v1/equipment",
        json={
            "equipment_code": "P-101",
            "name": "Process Water Pump",
            "category": "Centrifugal Pump",
            "department": "Utilities",
            "operating_status": "Operational",
        },
        headers={**_auth(f"tok_a_{suffix}", org_a), "Idempotency-Key": f"eq-{suffix}"},
    )
    assert r_create.status_code == 201, r_create.text
    eq_id = r_create.json()["id"]

    # Case-insensitive duplicate rejected -> DUPLICATE_ID (409)
    r_dup = await client.post(
        "/api/v1/equipment",
        json={
            "equipment_code": "p-101",
            "name": "Duplicate Pump",
            "category": "Centrifugal Pump",
            "department": "Utilities",
        },
        headers=_auth(f"tok_a_{suffix}", org_a),
    )
    assert r_dup.status_code == 409
    assert r_dup.json()["code"] == "DUPLICATE_ID"

    # Cross-tenant lookup returns 404 (zero existence leakage)
    r_cross = await client.get(
        f"/api/v1/equipment/{eq_id}", headers=_auth(f"tok_b_{suffix}", org_b)
    )
    assert r_cross.status_code == 404

    # Upload equipment photo -> returns signed URL
    r_photo = await client.post(
        f"/api/v1/equipment/{eq_id}/photo",
        files={"file": ("pump.png", _png_bytes(), "image/png")},
        headers=_auth(f"tok_a_{suffix}", org_a),
    )
    assert r_photo.status_code == 200
    assert r_photo.json()["photo_url"] is not None

    # List summary counts match
    r_list = await client.get("/api/v1/equipment", headers=_auth(f"tok_a_{suffix}", org_a))
    assert r_list.status_code == 200
    assert r_list.json()["summary_counts"]["total"] == 1
    assert r_list.json()["summary_counts"]["operational"] == 1

    # Archive equipment (Admin allowed) -> excluded from default KPI counts
    r_arch = await client.post(
        f"/api/v1/equipment/{eq_id}/archive",
        headers=_auth(f"tok_a_{suffix}", org_a),
    )
    assert r_arch.status_code == 200
    assert r_arch.json()["archived_at"] is not None

    r_list_after = await client.get("/api/v1/equipment", headers=_auth(f"tok_a_{suffix}", org_a))
    assert r_list_after.json()["summary_counts"]["total"] == 0
    r_arch_only = await client.get(
        "/api/v1/equipment?archived_only=true", headers=_auth(f"tok_a_{suffix}", org_a)
    )
    assert r_arch_only.json()["total"] == 1

    # Profile update & avatar upload
    r_prof = await client.patch(
        "/api/v1/profile",
        json={"full_name": "Updated Admin", "theme": "dark"},
        headers=_auth(f"tok_a_{suffix}", org_a),
    )
    assert r_prof.status_code == 200
    assert r_prof.json()["full_name"] == "Updated Admin"
    assert r_prof.json()["theme"] == "dark"

    # Company update & logo upload (ADMIN)
    r_comp = await client.patch(
        "/api/v1/company",
        json={"timezone": "Asia/Karachi", "name": f"Atlas {suffix}"},
        headers=_auth(f"tok_a_{suffix}", org_a),
    )
    assert r_comp.status_code == 200
    assert r_comp.json()["name"] == f"Atlas {suffix}"

    r_logo = await client.post(
        "/api/v1/company/logo",
        files={"file": ("logo.png", _png_bytes(), "image/png")},
        headers=_auth(f"tok_a_{suffix}", org_a),
    )
    assert r_logo.status_code == 200
    assert r_logo.json()["logo_url"] is not None
