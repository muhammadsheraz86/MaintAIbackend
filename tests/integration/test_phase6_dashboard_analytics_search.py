"""Real Postgres RLS integration tests for Phase 6: Dashboard (T15), Analytics (T18), Search."""

from __future__ import annotations

import uuid
from datetime import date, timedelta

import pytest
from httpx import AsyncClient

from tests.fakes import FakeClerkClient, FakeTokenVerifier

pytestmark = pytest.mark.integration


def _auth(token: str, org_id: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": org_id}


async def test_t15_t18_dashboard_analytics_null_downtime_and_search(
    test_app_context: tuple[AsyncClient, FakeTokenVerifier, FakeClerkClient],
) -> None:
    client, verifier, clerk = test_app_context
    s = uuid.uuid4().hex[:8]

    # Org A: Admin, Manager, Engineer
    verifier.register(f"adm_{s}", clerk_user_id=f"c_adm_{s}")
    clerk.register_user(clerk_user_id=f"c_adm_{s}", email=f"adm_{s}@ex.com", full_name="Admin A")
    org_a = (
        await client.post(
            "/api/v1/workspace/provision",
            json={"name": f"Atlas {s}", "industry": "Chem", "timezone": "UTC"},
            headers={"Authorization": f"Bearer adm_{s}"},
        )
    ).json()["organization_id"]

    async def _invite(tag: str, role: str) -> tuple[str, str]:
        email = f"{tag}_{s}@ex.com"
        await client.post(
            "/api/v1/members/invite",
            json={"full_name": tag.upper(), "email": email, "role": role},
            headers=_auth(f"adm_{s}", org_a),
        )
        tok = f"{tag}_{s}"
        verifier.register(tok, clerk_user_id=f"c_{tok}")
        clerk.register_user(clerk_user_id=f"c_{tok}", email=email, full_name=tag.upper())
        m = next(
            x
            for x in (await client.get("/api/v1/members", headers=_auth(tok, org_a))).json()[
                "items"
            ]
            if x["email"] == email
        )
        return tok, m["user_id"]

    mgr_tok, _ = await _invite("mgr", "MANAGER")
    eng_tok, eng_uid = await _invite("eng", "ENGINEER")

    # Org B (must never leak into Org A dashboard/analytics/search)
    verifier.register(f"b_{s}", clerk_user_id=f"c_b_{s}")
    clerk.register_user(clerk_user_id=f"c_b_{s}", email=f"b_{s}@ex.com", full_name="Admin B")
    org_b = (
        await client.post(
            "/api/v1/workspace/provision",
            json={"name": f"Beta {s}", "industry": "Power", "timezone": "UTC"},
            headers={"Authorization": f"Bearer b_{s}"},
        )
    ).json()["organization_id"]
    await client.post(
        "/api/v1/equipment",
        json={
            "equipment_code": "SECRET-999",
            "name": "Hidden Asset",
            "category": "Boiler",
            "department": "Steam Plant",
        },
        headers=_auth(f"b_{s}", org_b),
    )

    eq_id = (
        await client.post(
            "/api/v1/equipment",
            json={
                "equipment_code": "P-101",
                "name": "Process Pump",
                "category": "Centrifugal Pump",
                "department": "Utilities",
            },
            headers=_auth(eng_tok, org_a),
        )
    ).json()["id"]

    # Submitted critical fault + draft fault (draft excluded from trend)
    await client.post(
        "/api/v1/faults",
        json={
            "equipment_id": eq_id,
            "symptoms": "Steam hiss hazard",
            "danger_flag": True,
            "submit": True,
        },
        headers=_auth(eng_tok, org_a),
    )
    await client.post(
        "/api/v1/faults",
        json={"equipment_id": eq_id, "symptoms": "Draft note", "submit": False},
        headers=_auth(eng_tok, org_a),
    )

    # Upcoming PM due tomorrow (Due Soon)
    tomorrow = date(2026, 12, 19) + timedelta(days=1)
    await client.post(
        "/api/v1/maintenance",
        json={"equipment_id": eq_id, "due_date": tomorrow.isoformat()},
        headers=_auth(eng_tok, org_a),
    )

    # WO 1 completed WITH downtime_hours=4.25; WO 2 completed with NULL downtime
    wo1 = (
        await client.post(
            "/api/v1/work-orders",
            json={"equipment_id": eq_id, "priority": "High", "issue": "Bearing noise"},
            headers=_auth(eng_tok, org_a),
        )
    ).json()
    wo2 = (
        await client.post(
            "/api/v1/work-orders",
            json={"equipment_id": eq_id, "priority": "Low", "issue": "Seal check"},
            headers=_auth(eng_tok, org_a),
        )
    ).json()
    for wo, dt_val in [(wo1, "4.25"), (wo2, None)]:
        r_a = await client.post(
            f"/api/v1/work-orders/{wo['id']}/approve-assign",
            json={"engineer_id": eng_uid, "version": wo["version"]},
            headers=_auth(mgr_tok, org_a),
        )
        r_s = await client.post(
            f"/api/v1/work-orders/{wo['id']}/transition",
            json={"action": "start", "version": r_a.json()["version"]},
            headers=_auth(eng_tok, org_a),
        )
        complete_body: dict[str, object] = {"action": "complete", "version": r_s.json()["version"]}
        if dt_val is not None:
            complete_body["downtime_hours"] = dt_val
        await client.post(
            f"/api/v1/work-orders/{wo['id']}/transition",
            json=complete_body,
            headers=_auth(eng_tok, org_a),
        )

    # T15: Dashboard matches exact persisted records
    dash = (await client.get("/api/v1/dashboard", headers=_auth(eng_tok, org_a))).json()
    assert dash["kpis"]["total_equipment"] == 1
    assert dash["kpis"]["critical_faults"] == 1
    assert dash["kpis"]["open_work_orders"] == 0
    assert dash["kpis"]["upcoming_pm"] == 1
    assert dash["quick_actions"]["can_create_work_order"] is True

    # Admin quick actions reflect permissions
    dash_adm = (await client.get("/api/v1/dashboard", headers=_auth(f"adm_{s}", org_a))).json()
    assert dash_adm["quick_actions"]["can_create_work_order"] is False
    assert dash_adm["quick_actions"]["can_create_fault"] is False

    # T18: Analytics NULL downtime excluded (count=1, sum=4.25), zero Org B leakage
    ana = (
        await client.get(
            f"/api/v1/analytics/overview?department=Utilities&to_date={tomorrow.isoformat()}",
            headers=_auth(eng_tok, org_a),
        )
    ).json()
    assert ana["kpis"]["recorded_downtime_hours"] == 4.25
    assert ana["kpis"]["downtime_records_count"] == 1
    assert len(ana["work_order_status_distribution"]) == 6
    assert ana["corrective_vs_preventive"]["corrective"] == 2
    assert ana["corrective_vs_preventive"]["preventive"] == 1

    # Global search never leaks Org B assets
    srch = (await client.get("/api/v1/search?q=SECRET", headers=_auth(eng_tok, org_a))).json()
    assert srch["equipment"] == []
    srch_ok = (await client.get("/api/v1/search?q=P-101", headers=_auth(eng_tok, org_a))).json()
    assert len(srch_ok["equipment"]) == 1
