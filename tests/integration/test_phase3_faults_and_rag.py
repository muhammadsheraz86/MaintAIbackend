"""Real Postgres RLS integration tests for Phase 3: Faults (T04) & RAG Knowledge Base (T17)."""

from __future__ import annotations

import io
import uuid

import pytest
from httpx import AsyncClient
from PIL import Image

from tests.fakes import FakeClerkClient, FakeTokenVerifier

pytestmark = pytest.mark.integration


def _auth(token: str, org_id: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": org_id}


def _png_bytes(color: tuple[int, int, int]) -> bytes:
    img = Image.new("RGB", (64, 64), color=color)
    buf = io.BytesIO()
    try:
        img.save(buf, format="PNG")
        return buf.getvalue()
    finally:
        img.close()
        buf.close()


async def test_t04_fault_intake_readings_null_attachments_and_admin_readonly(
    test_app_context: tuple[AsyncClient, FakeTokenVerifier, FakeClerkClient],
) -> None:
    client, verifier, clerk = test_app_context
    suffix = uuid.uuid4().hex[:8]

    # Provision Org + invite Engineer
    verifier.register(f"adm_{suffix}", clerk_user_id=f"c_adm_{suffix}")
    clerk.register_user(
        clerk_user_id=f"c_adm_{suffix}", email=f"adm_{suffix}@ex.com", full_name="Admin"
    )
    org_id = (
        await client.post(
            "/api/v1/workspace/provision",
            json={"name": f"Atlas {suffix}", "industry": "Chem", "timezone": "Asia/Karachi"},
            headers={"Authorization": f"Bearer adm_{suffix}"},
        )
    ).json()["organization_id"]

    eng_email = f"eng_{suffix}@ex.com"
    await client.post(
        "/api/v1/members/invite",
        json={"full_name": "Saad", "email": eng_email, "role": "ENGINEER"},
        headers=_auth(f"adm_{suffix}", org_id),
    )
    verifier.register(f"eng_{suffix}", clerk_user_id=f"c_eng_{suffix}")
    clerk.register_user(clerk_user_id=f"c_eng_{suffix}", email=eng_email, full_name="Saad")

    eq_id = (
        await client.post(
            "/api/v1/equipment",
            json={
                "equipment_code": "P-101",
                "name": "Process Pump",
                "category": "Centrifugal Pump",
                "department": "Utilities",
            },
            headers=_auth(f"eng_{suffix}", org_id),
        )
    ).json()["id"]

    # ADMIN is strictly read-only on faults -> 403
    r_adm_fault = await client.post(
        "/api/v1/faults",
        json={"equipment_id": eq_id, "symptoms": "Should fail"},
        headers=_auth(f"adm_{suffix}", org_id),
    )
    assert r_adm_fault.status_code == 403

    # Photo-only flow: save draft -> upload image -> submit
    r_draft = await client.post(
        "/api/v1/faults",
        json={"equipment_id": eq_id, "parameters": {"vibration_mm_s": 8.4}},
        headers=_auth(f"eng_{suffix}", org_id),
    )
    assert r_draft.status_code == 201
    fault_id = r_draft.json()["id"]
    assert r_draft.json()["parameters"]["temperature_c"] is None

    img_bytes = _png_bytes((15, 90, 180))
    r_att1 = await client.post(
        f"/api/v1/faults/{fault_id}/attachments",
        files={"file": ("photo1.png", img_bytes, "image/png")},
        headers=_auth(f"eng_{suffix}", org_id),
    )
    assert r_att1.status_code == 201
    att_id = r_att1.json()["id"]

    # SHA-256 dedupe returns existing attachment instead of duplicating
    r_att_dup = await client.post(
        f"/api/v1/faults/{fault_id}/attachments",
        files={"file": ("photo1_copy.png", img_bytes, "image/png")},
        headers=_auth(f"eng_{suffix}", org_id),
    )
    assert r_att_dup.status_code == 201
    assert r_att_dup.json()["id"] == att_id

    # Invalid file rejected cleanly
    r_bad_file = await client.post(
        f"/api/v1/faults/{fault_id}/attachments",
        files={"file": ("malware.exe", b"MZnotanimage", "image/png")},
        headers=_auth(f"eng_{suffix}", org_id),
    )
    assert r_bad_file.status_code == 400

    # Submit fault -> attachments now locked against deletion (ADR-006)
    r_sub = await client.patch(
        f"/api/v1/faults/{fault_id}",
        json={"submit": True},
        headers=_auth(f"eng_{suffix}", org_id),
    )
    assert r_sub.status_code == 200
    assert r_sub.json()["status"] == "submitted"

    r_del = await client.delete(
        f"/api/v1/faults/{fault_id}/attachments/{att_id}",
        headers=_auth(f"eng_{suffix}", org_id),
    )
    assert r_del.status_code == 409


async def test_t17_rag_upload_rbac_and_cross_tenant_vector_isolation(
    test_app_context: tuple[AsyncClient, FakeTokenVerifier, FakeClerkClient],
) -> None:
    client, verifier, clerk = test_app_context
    suffix = uuid.uuid4().hex[:8]

    # Org A (Admin + Engineer)
    verifier.register(f"aa_{suffix}", clerk_user_id=f"c_aa_{suffix}")
    clerk.register_user(clerk_user_id=f"c_aa_{suffix}", email=f"aa_{suffix}@ex.com", full_name="A")
    org_a = (
        await client.post(
            "/api/v1/workspace/provision",
            json={"name": f"Alpha {suffix}", "industry": "Chem", "timezone": "UTC"},
            headers={"Authorization": f"Bearer aa_{suffix}"},
        )
    ).json()["organization_id"]

    eng_a_email = f"ea_{suffix}@ex.com"
    await client.post(
        "/api/v1/members/invite",
        json={"full_name": "Eng A", "email": eng_a_email, "role": "ENGINEER"},
        headers=_auth(f"aa_{suffix}", org_a),
    )
    verifier.register(f"ea_{suffix}", clerk_user_id=f"c_ea_{suffix}")
    clerk.register_user(clerk_user_id=f"c_ea_{suffix}", email=eng_a_email, full_name="Eng A")

    # Org B (Admin)
    verifier.register(f"ab_{suffix}", clerk_user_id=f"c_ab_{suffix}")
    clerk.register_user(clerk_user_id=f"c_ab_{suffix}", email=f"ab_{suffix}@ex.com", full_name="B")
    org_b = (
        await client.post(
            "/api/v1/workspace/provision",
            json={"name": f"Beta {suffix}", "industry": "Power", "timezone": "UTC"},
            headers={"Authorization": f"Bearer ab_{suffix}"},
        )
    ).json()["organization_id"]

    eq_a = (
        await client.post(
            "/api/v1/equipment",
            json={
                "equipment_code": "P-101",
                "name": "Process Pump",
                "category": "Centrifugal Pump",
                "department": "Utilities",
            },
            headers=_auth(f"aa_{suffix}", org_a),
        )
    ).json()["id"]

    manual_md = (
        b"# P-101 Mechanical Seal SOP\n\n"
        b"Flush line pressure must remain steady during operation. "
        b"Isolate suction and discharge valves and complete LOTO before inspecting seal faces.\n"
    )

    # Engineer cannot upload (403)
    r_eng_up = await client.post(
        "/api/v1/knowledge/documents",
        files={"file": ("p101.md", manual_md, "text/markdown")},
        data={"title": "P-101 Seal SOP", "equipment_id": eq_a},
        headers=_auth(f"ea_{suffix}", org_a),
    )
    assert r_eng_up.status_code == 403

    # Admin uploads successfully
    r_up = await client.post(
        "/api/v1/knowledge/documents",
        files={"file": ("p101.md", manual_md, "text/markdown")},
        data={"title": "P-101 Seal SOP", "equipment_id": eq_a},
        headers=_auth(f"aa_{suffix}", org_a),
    )
    assert r_up.status_code == 201, r_up.text
    doc_id = r_up.json()["id"]
    assert r_up.json()["status"] == "ready"
    assert r_up.json()["chunk_count"] >= 1

    # Engineer in Org A CAN search and retrieve citations
    r_search_a = await client.get(
        f"/api/v1/knowledge/search?q=mechanical%20seal%20flush&equipment_id={eq_a}",
        headers=_auth(f"ea_{suffix}", org_a),
    )
    assert r_search_a.status_code == 200
    assert len(r_search_a.json()["hits"]) >= 1
    assert r_search_a.json()["hits"][0]["citation_id"].startswith("DOC:")

    # Org B CANNOT read Org A's document (404) or retrieve Org A's chunks via hybrid search
    r_cross_doc = await client.get(
        f"/api/v1/knowledge/documents/{doc_id}",
        headers=_auth(f"ab_{suffix}", org_b),
    )
    assert r_cross_doc.status_code == 404

    r_search_b = await client.get(
        "/api/v1/knowledge/search?q=mechanical%20seal%20flush",
        headers=_auth(f"ab_{suffix}", org_b),
    )
    assert r_search_b.status_code == 200
    assert r_search_b.json()["hits"] == []
