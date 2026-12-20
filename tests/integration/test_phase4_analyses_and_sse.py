"""Real Postgres RLS integration tests for Phase 4: AI pipeline (T05, T06, T17 citations)."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from httpx import AsyncClient

from tests.fakes import FakeClerkClient, FakeTokenVerifier

pytestmark = pytest.mark.integration


def _auth(token: str, org_id: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": org_id}


async def test_t05_t06_analysis_lifecycle_retry_review_and_step_check(
    test_app_context: tuple[AsyncClient, FakeTokenVerifier, FakeClerkClient],
) -> None:
    client, verifier, clerk = test_app_context
    suffix = uuid.uuid4().hex[:8]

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
                "equipment_code": "B-401",
                "name": "Steam Boiler",
                "category": "Boiler",
                "department": "Steam Plant",
            },
            headers=_auth(f"eng_{suffix}", org_id),
        )
    ).json()["id"]

    # Create hazard-flagged fault report
    fault_id = (
        await client.post(
            "/api/v1/faults",
            json={
                "equipment_id": eq_id,
                "symptoms": "Visible steam hiss near flange gasket",
                "danger_flag": True,
                "submit": True,
            },
            headers=_auth(f"eng_{suffix}", org_id),
        )
    ).json()["id"]

    # ADMIN cannot run AI analysis (strictly read-only per ADR-001)
    r_adm = await client.post(
        f"/api/v1/faults/{fault_id}/analyses",
        json={"mode": "standard"},
        headers=_auth(f"adm_{suffix}", org_id),
    )
    assert r_adm.status_code == 403

    # Engineer runs analysis -> 202 Accepted
    r_run = await client.post(
        f"/api/v1/faults/{fault_id}/analyses",
        json={"mode": "standard"},
        headers=_auth(f"eng_{suffix}", org_id),
    )
    assert r_run.status_code == 202
    analysis_id = r_run.json()["id"]
    assert r_run.json()["attempt_no"] == 1

    # Poll until background runner completes (fake LLM completes in milliseconds)
    final_body: dict[str, object] = {}
    for _ in range(30):
        poll = await client.get(
            f"/api/v1/analyses/{analysis_id}",
            headers=_auth(f"eng_{suffix}", org_id),
        )
        assert poll.status_code == 200
        final_body = poll.json()
        if final_body["status"] in ("ready", "failed"):
            break
        await asyncio.sleep(0.1)

    assert final_body["status"] == "ready"
    result = final_body["structured_result"]
    assert isinstance(result, dict)
    assert result["risk_level"] == "critical"
    assert str(result["safety_warning"]).startswith("STOP WORK / ESCALATE:")

    # Retry creates attempt_no=2 on the SAME fault_id (never duplicates fault)
    r_retry = await client.post(
        f"/api/v1/faults/{fault_id}/analyses",
        json={"mode": "standard"},
        headers=_auth(f"eng_{suffix}", org_id),
    )
    assert r_retry.status_code == 202
    assert r_retry.json()["attempt_no"] == 2
    assert r_retry.json()["fault_id"] == fault_id

    # Step check-off works
    r_step = await client.patch(
        f"/api/v1/analyses/{analysis_id}/steps/1",
        json={"checked": True, "note": "Isolated and barricaded area"},
        headers=_auth(f"eng_{suffix}", org_id),
    )
    assert r_step.status_code == 200
    assert r_step.json()["checked"] is True

    # Review without verified_evidence -> 422
    r_rev_bad = await client.post(
        f"/api/v1/analyses/{analysis_id}/review",
        json={"verified_finding": "Gasket failure confirmed"},
        headers=_auth(f"eng_{suffix}", org_id),
    )
    assert r_rev_bad.status_code == 422

    # Valid review marks fault reviewed
    r_rev_ok = await client.post(
        f"/api/v1/analyses/{analysis_id}/review",
        json={
            "verified_finding": "Gasket blow-out confirmed",
            "verified_evidence": "Observed during safe cold inspection",
        },
        headers=_auth(f"eng_{suffix}", org_id),
    )
    assert r_rev_ok.status_code == 200

    # Follow-up chat persists user + assistant turn
    r_chat = await client.post(
        f"/api/v1/analyses/{analysis_id}/messages",
        json={"content": "What should I verify before re-pressurizing?"},
        headers=_auth(f"eng_{suffix}", org_id),
    )
    assert r_chat.status_code == 201
    assert r_chat.json()["user_message"]["role"] == "user"
    assert r_chat.json()["assistant_message"]["role"] == "assistant"
