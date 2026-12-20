"""Real Postgres RLS integration tests for Phase 5 (T07-T13, T19, concurrent WO, safeguards)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import date, timedelta

import pytest
from httpx import AsyncClient

from tests.fakes import FakeClerkClient, FakeTokenVerifier

pytestmark = pytest.mark.integration


def _auth(token: str, org_id: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": org_id}


async def test_t07_to_t13_t19_pm_wo_notifications_and_safeguards(
    test_app_context: tuple[AsyncClient, FakeTokenVerifier, FakeClerkClient],
) -> None:
    client, verifier, clerk = test_app_context
    s = uuid.uuid4().hex[:8]

    # Setup Org A: Admin, Manager, Engineer 1, Engineer 2
    verifier.register(f"adm_{s}", clerk_user_id=f"c_adm_{s}")
    clerk.register_user(clerk_user_id=f"c_adm_{s}", email=f"adm_{s}@ex.com", full_name="Admin")
    org_id = (
        await client.post(
            "/api/v1/workspace/provision",
            json={"name": f"Atlas {s}", "industry": "Chem", "timezone": "UTC"},
            headers={"Authorization": f"Bearer adm_{s}"},
        )
    ).json()["organization_id"]

    async def _add_user(tag: str, name: str, role: str) -> tuple[str, str]:
        email = f"{tag}_{s}@ex.com"
        await client.post(
            "/api/v1/members/invite",
            json={"full_name": name, "email": email, "role": role},
            headers=_auth(f"adm_{s}", org_id),
        )
        tok = f"{tag}_{s}"
        verifier.register(tok, clerk_user_id=f"c_{tok}")
        clerk.register_user(clerk_user_id=f"c_{tok}", email=email, full_name=name)
        r_m = await client.get("/api/v1/members", headers=_auth(tok, org_id))
        member = next(m for m in r_m.json()["items"] if m["email"] == email)
        return tok, member["user_id"]

    mgr_tok, _ = await _add_user("mgr", "Manager M", "MANAGER")
    eng1_tok, eng1_uid = await _add_user("e1", "Saad Usman", "ENGINEER")
    eng2_tok, _ = await _add_user("e2", "Sara Khan", "ENGINEER")

    eq_id = (
        await client.post(
            "/api/v1/equipment",
            json={
                "equipment_code": "P-101",
                "name": "Process Pump",
                "category": "Centrifugal Pump",
                "department": "Utilities",
            },
            headers=_auth(eng1_tok, org_id),
        )
    ).json()["id"]

    # --- T07 & T08: PM schedules (FakeClock in conftest = 2026-12-19) ---
    pm_today = (
        await client.post(
            "/api/v1/maintenance",
            json={"equipment_id": eq_id, "due_date": date(2026, 12, 19).isoformat()},
            headers=_auth(eng1_tok, org_id),
        )
    ).json()
    assert pm_today["status"] == "Due Date"

    pm_soon = (
        await client.post(
            "/api/v1/maintenance",
            json={
                "equipment_id": eq_id,
                "due_date": (date(2026, 12, 19) + timedelta(days=1)).isoformat(),
            },
            headers=_auth(eng1_tok, org_id),
        )
    ).json()
    assert pm_soon["status"] == "Due Soon"

    # Engineer 2 denied completing Engineer 1's PM
    r_pm_denied = await client.post(
        f"/api/v1/maintenance/{pm_today['id']}/complete",
        headers=_auth(eng2_tok, org_id),
    )
    assert r_pm_denied.status_code == 403

    # Active PM blocks equipment archive (GAP-002 verified!)
    r_arch_blocked = await client.post(
        f"/api/v1/equipment/{eq_id}/archive",
        headers=_auth(mgr_tok, org_id),
    )
    assert r_arch_blocked.status_code == 409

    # Owner completes PM
    r_pm_done = await client.post(
        f"/api/v1/maintenance/{pm_today['id']}/complete",
        headers=_auth(eng1_tok, org_id),
    )
    assert r_pm_done.status_code == 200
    assert r_pm_done.json()["status"] == "Completed"

    # --- T09: Concurrent WO creation produces strictly consecutive unique WO numbers ---
    r_wo1, r_wo2 = await asyncio.gather(
        client.post(
            "/api/v1/work-orders",
            json={"equipment_id": eq_id, "priority": "High", "issue": "Issue 1"},
            headers=_auth(eng1_tok, org_id),
        ),
        client.post(
            "/api/v1/work-orders",
            json={"equipment_id": eq_id, "priority": "Low", "issue": "Issue 2"},
            headers=_auth(eng1_tok, org_id),
        ),
    )
    assert r_wo1.status_code == 201 and r_wo2.status_code == 201
    wo_nos = sorted([r_wo1.json()["work_order_no"], r_wo2.json()["work_order_no"]])
    assert wo_nos == ["WO-001", "WO-002"]

    wo1 = r_wo1.json() if r_wo1.json()["work_order_no"] == "WO-001" else r_wo2.json()
    wo2 = r_wo2.json() if r_wo2.json()["work_order_no"] == "WO-002" else r_wo1.json()

    # Cancel WO-001 (Manager only); verify WO-003 is next (never reused)
    r_cancel = await client.post(
        f"/api/v1/work-orders/{wo1['id']}/cancel",
        json={"version": wo1["version"]},
        headers=_auth(mgr_tok, org_id),
    )
    assert r_cancel.status_code == 200
    assert r_cancel.json()["status"] == "CANCELLED"

    r_wo3 = await client.post(
        "/api/v1/work-orders",
        json={"equipment_id": eq_id, "priority": "Medium", "issue": "Issue 3"},
        headers=_auth(eng1_tok, org_id),
    )
    assert r_wo3.json()["work_order_no"] == "WO-003"

    # --- T10-T13: Approval, ownership, edit IN_PROGRESS, pause/resume, complete w/ downtime ---
    r_eng_app = await client.post(
        f"/api/v1/work-orders/{wo2['id']}/approve-assign",
        json={"engineer_id": eng1_uid, "version": wo2["version"]},
        headers=_auth(eng1_tok, org_id),
    )
    assert r_eng_app.status_code == 403

    r_app = await client.post(
        f"/api/v1/work-orders/{wo2['id']}/approve-assign",
        json={"engineer_id": eng1_uid, "version": wo2["version"]},
        headers=_auth(mgr_tok, org_id),
    )
    assert r_app.status_code == 200
    v = r_app.json()["version"]

    # Wrong engineer cannot start
    r_wrong = await client.post(
        f"/api/v1/work-orders/{wo2['id']}/transition",
        json={"action": "start", "version": v},
        headers=_auth(eng2_tok, org_id),
    )
    assert r_wrong.status_code == 403

    # Start -> Edit -> Wait for Parts -> Resume -> Complete (with downtime_hours)
    r_start = await client.post(
        f"/api/v1/work-orders/{wo2['id']}/transition",
        json={"action": "start", "version": v},
        headers=_auth(eng1_tok, org_id),
    )
    v = r_start.json()["version"]
    r_edit = await client.patch(
        f"/api/v1/work-orders/{wo2['id']}",
        json={"issue": "Updated issue in progress", "priority": "High", "version": v},
        headers=_auth(eng1_tok, org_id),
    )
    assert r_edit.status_code == 200
    v = r_edit.json()["version"]

    r_wait = await client.post(
        f"/api/v1/work-orders/{wo2['id']}/transition",
        json={"action": "wait_for_parts", "version": v},
        headers=_auth(eng1_tok, org_id),
    )
    assert r_wait.status_code == 200
    v = r_wait.json()["version"]

    # Edit denied while WAITING_FOR_PARTS
    r_edit_bad = await client.patch(
        f"/api/v1/work-orders/{wo2['id']}",
        json={"issue": "Should fail", "version": v},
        headers=_auth(eng1_tok, org_id),
    )
    assert r_edit_bad.status_code == 409

    r_res = await client.post(
        f"/api/v1/work-orders/{wo2['id']}/transition",
        json={"action": "resume", "version": v},
        headers=_auth(eng1_tok, org_id),
    )
    v = r_res.json()["version"]

    r_done = await client.post(
        f"/api/v1/work-orders/{wo2['id']}/transition",
        json={"action": "complete", "version": v, "downtime_hours": "3.50"},
        headers=_auth(eng1_tok, org_id),
    )
    assert r_done.status_code == 200
    assert r_done.json()["status"] == "COMPLETED"
    assert str(r_done.json()["downtime_hours"]) == "3.50"

    # --- T19: Bell-popover notifications, dedupe PM sync, mark read & read-all ---
    r_notif_1 = await client.get("/api/v1/notifications", headers=_auth(eng1_tok, org_id))
    assert r_notif_1.status_code == 200
    count_1 = len(r_notif_1.json()["items"])
    assert count_1 >= 1

    # Repeated fetch MUST NOT duplicate PM reminders
    r_notif_2 = await client.get("/api/v1/notifications", headers=_auth(eng1_tok, org_id))
    assert len(r_notif_2.json()["items"]) == count_1

    first_id = r_notif_1.json()["items"][0]["id"]
    r_read_one = await client.patch(
        f"/api/v1/notifications/{first_id}/read",
        headers=_auth(eng1_tok, org_id),
    )
    assert r_read_one.status_code == 200
    assert r_read_one.json()["read_at"] is not None

    r_read_all = await client.post(
        "/api/v1/notifications/read-all",
        headers=_auth(eng1_tok, org_id),
    )
    assert r_read_all.status_code == 200

    r_badge = await client.get(
        "/api/v1/notifications/unread-count", headers=_auth(eng1_tok, org_id)
    )
    assert r_badge.json()["unread_count"] == 0
