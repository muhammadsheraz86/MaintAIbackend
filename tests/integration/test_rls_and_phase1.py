"""Real PostgreSQL RLS & Phase 1 integration tests (T01, T14, idempotency, append-only audit)."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fakes import FakeClerkClient, FakeTokenVerifier

pytestmark = pytest.mark.integration


def _auth(token: str, org_id: str | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {token}"}
    if org_id is not None:
        headers["X-Organization-Id"] = org_id
    return headers


async def test_t01_cross_tenant_isolation_and_pretenant_idempotency(
    test_app_context: tuple[AsyncClient, FakeTokenVerifier, FakeClerkClient],
    test_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    client, verifier, clerk = test_app_context
    suffix = uuid.uuid4().hex[:8]

    verifier.register(f"tok_a_{suffix}", clerk_user_id=f"clerk_a_{suffix}")
    clerk.register_user(
        clerk_user_id=f"clerk_a_{suffix}",
        email=f"admin_a_{suffix}@example.com",
        full_name="Admin Alpha",
    )
    verifier.register(f"tok_b_{suffix}", clerk_user_id=f"clerk_b_{suffix}")
    clerk.register_user(
        clerk_user_id=f"clerk_b_{suffix}",
        email=f"admin_b_{suffix}@example.com",
        full_name="Admin Beta",
    )

    # 1. Provision Org A with Idempotency-Key
    idem_key = f"prov-{suffix}"
    payload_a = {
        "name": f"Company Alpha {suffix}",
        "industry": "Petrochemical",
        "timezone": "Asia/Karachi",
    }
    r1 = await client.post(
        "/api/v1/workspace/provision",
        json=payload_a,
        headers={**_auth(f"tok_a_{suffix}"), "Idempotency-Key": idem_key},
    )
    assert r1.status_code == 201, r1.text
    org_a_id = r1.json()["organization_id"]

    # Replay same key + same body -> 200 with same org ID
    r_replay = await client.post(
        "/api/v1/workspace/provision",
        json=payload_a,
        headers={**_auth(f"tok_a_{suffix}"), "Idempotency-Key": idem_key},
    )
    assert r_replay.status_code == 200
    assert r_replay.json()["organization_id"] == org_a_id
    assert r_replay.json()["replayed"] is True

    # Reuse same key + different body -> 409 CONFLICT
    r_conflict = await client.post(
        "/api/v1/workspace/provision",
        json={**payload_a, "name": "Different Company"},
        headers={**_auth(f"tok_a_{suffix}"), "Idempotency-Key": idem_key},
    )
    assert r_conflict.status_code == 409
    assert r_conflict.json()["code"] == "CONFLICT"

    # 2. Provision Org B
    r_b = await client.post(
        "/api/v1/workspace/provision",
        json={"name": f"Company Beta {suffix}", "industry": "Energy", "timezone": "UTC"},
        headers=_auth(f"tok_b_{suffix}"),
    )
    assert r_b.status_code == 201
    org_b_id = r_b.json()["organization_id"]

    # 3. T01: Company B user requesting Company A via X-Organization-Id -> 403 ACCESS_DENIED
    r_foreign = await client.get("/api/v1/members", headers=_auth(f"tok_b_{suffix}", org_a_id))
    assert r_foreign.status_code == 403
    assert r_foreign.json()["code"] == "ACCESS_DENIED"

    # 4. Direct SQL query via app_runtime WITHOUT app.org_id returns ZERO rows across RLS tables
    async with test_session_factory() as session:
        count_orgs = (
            await session.execute(text("SELECT count(*) FROM organizations"))
        ).scalar_one()
        count_members = (
            await session.execute(text("SELECT count(*) FROM organization_members"))
        ).scalar_one()
        count_logs = (
            await session.execute(text("SELECT count(*) FROM activity_logs"))
        ).scalar_one()
        assert count_orgs == 0
        assert count_members == 0
        assert count_logs == 0

    # 5. Append-only audit log: app_runtime MUST be denied UPDATE/DELETE on activity_logs
    async with test_session_factory() as session:
        await session.execute(
            text("SELECT set_config('app.org_id', :org_id, true)"),
            {"org_id": org_a_id},
        )
        with pytest.raises(DBAPIError):
            await session.execute(
                text("UPDATE activity_logs SET action = 'tampered' WHERE organization_id = :org"),
                {"org": org_a_id},
            )
        await session.rollback()

    # 6. Cross-tenant member lookup/mutation returns 404 (no existence leakage)
    r_list_b = await client.get("/api/v1/members", headers=_auth(f"tok_b_{suffix}", org_b_id))
    assert r_list_b.status_code == 200
    member_b_id = r_list_b.json()["items"][0]["id"]

    r_cross_patch = await client.patch(
        f"/api/v1/members/{member_b_id}/role",
        json={"role": "ENGINEER"},
        headers=_auth(f"tok_a_{suffix}", org_a_id),
    )
    assert r_cross_patch.status_code == 404
    assert r_cross_patch.json()["code"] == "NOT_FOUND"


async def test_t14_invite_claim_non_admin_denied_last_admin_and_revoke(
    test_app_context: tuple[AsyncClient, FakeTokenVerifier, FakeClerkClient],
) -> None:
    client, verifier, clerk = test_app_context
    suffix = uuid.uuid4().hex[:8]

    verifier.register(f"tok_adm_{suffix}", clerk_user_id=f"clerk_adm_{suffix}")
    clerk.register_user(
        clerk_user_id=f"clerk_adm_{suffix}",
        email=f"adm_{suffix}@example.com",
        full_name="Org Admin",
    )
    r_org = await client.post(
        "/api/v1/workspace/provision",
        json={"name": f"Plant {suffix}", "industry": "Chemicals", "timezone": "UTC"},
        headers=_auth(f"tok_adm_{suffix}"),
    )
    assert r_org.status_code == 201
    org_id = r_org.json()["organization_id"]
    admin_member_id = r_org.json()["member_id"]

    # Last-admin safeguard: cannot revoke or demote sole admin
    r_demote = await client.patch(
        f"/api/v1/members/{admin_member_id}/role",
        json={"role": "MANAGER"},
        headers=_auth(f"tok_adm_{suffix}", org_id),
    )
    assert r_demote.status_code == 409

    # Invite an engineer
    eng_email = f"eng_{suffix}@example.com"
    r_inv = await client.post(
        "/api/v1/members/invite",
        json={"full_name": "Saad Usman", "email": eng_email, "role": "ENGINEER"},
        headers={**_auth(f"tok_adm_{suffix}", org_id), "Idempotency-Key": f"inv-{suffix}"},
    )
    assert r_inv.status_code == 201

    # Idempotent invite replay
    r_inv_replay = await client.post(
        "/api/v1/members/invite",
        json={"full_name": "Saad Usman", "email": eng_email, "role": "ENGINEER"},
        headers={**_auth(f"tok_adm_{suffix}", org_id), "Idempotency-Key": f"inv-{suffix}"},
    )
    assert r_inv_replay.status_code == 200
    assert r_inv_replay.json()["id"] == r_inv.json()["id"]

    # Engineer logs in -> lazy provision claims pending invite automatically
    verifier.register(f"tok_eng_{suffix}", clerk_user_id=f"clerk_eng_{suffix}")
    clerk.register_user(
        clerk_user_id=f"clerk_eng_{suffix}",
        email=eng_email,
        full_name="Saad Usman",
    )
    r_eng_list = await client.get("/api/v1/members", headers=_auth(f"tok_eng_{suffix}", org_id))
    assert r_eng_list.status_code == 200
    eng_member_id = next(m["id"] for m in r_eng_list.json()["items"] if m["email"] == eng_email)

    # Non-admin denied invite & access log
    r_eng_inv = await client.post(
        "/api/v1/members/invite",
        json={"full_name": "X Y", "email": f"x_{suffix}@example.com", "role": "ENGINEER"},
        headers=_auth(f"tok_eng_{suffix}", org_id),
    )
    assert r_eng_inv.status_code == 403
    r_eng_act = await client.get(
        "/api/v1/members/activity", headers=_auth(f"tok_eng_{suffix}", org_id)
    )
    assert r_eng_act.status_code == 403

    # Admin revokes engineer -> blocked on very next request even with unexpired token
    r_rev = await client.post(
        f"/api/v1/members/{eng_member_id}/revoke",
        headers=_auth(f"tok_adm_{suffix}", org_id),
    )
    assert r_rev.status_code == 200
    assert r_rev.json()["status"] == "revoked"

    r_after = await client.get("/api/v1/members", headers=_auth(f"tok_eng_{suffix}", org_id))
    assert r_after.status_code == 403

    # Admin can view audit trail
    r_act = await client.get("/api/v1/members/activity", headers=_auth(f"tok_adm_{suffix}", org_id))
    assert r_act.status_code == 200
    actions = {item["action"] for item in r_act.json()["items"]}
    assert {
        "workspace_provisioned",
        "member_invited",
        "invite_accepted",
        "member_revoked",
    } <= actions
