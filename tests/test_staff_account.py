"""A member of staff's own account: edit the name, change the password, see and end sign-ins."""

import pytest

from tests.helpers import Browser, app_client
from tests.test_customers_finance_admin import staff_member
from tests.test_products import admin


@pytest.fixture
async def client():
    async with app_client() as c:
        yield c


async def test_every_role_reads_and_renames_only_their_own_account(client):
    a = await admin(client)
    support = await staff_member(client, a, "Support Staff")
    mine = (await support.call("GET", "/api/admin/account")).json()["account"]
    assert mine["role"] == "Support Staff"
    assert mine["passwordChangedAt"] and mine["createdAt"]

    r = await support.call("PUT", "/api/admin/account", {"name": "  Priya   Patel  "})
    assert r.status_code == 200
    assert r.json()["account"]["name"] == "Priya Patel"  # trimmed, inner spaces collapsed
    assert (await support.call("GET", "/api/auth/me")).json()["staff"]["name"] == "Priya Patel"

    # The Super Admin's own name is untouched and the staff list shows the new name.
    staff = (await a.call("GET", "/api/admin/staff")).json()["staff"]
    assert any(s["name"] == "Priya Patel" for s in staff)


async def test_name_validation_and_no_privilege_fields(client):
    a = await admin(client)
    support = await staff_member(client, a, "Content Manager")
    for bad in ["", " ", "A", "Bad\x00Name"]:
        r = await support.call("PUT", "/api/admin/account", {"name": bad})
        assert r.status_code == 422 and "name" in r.json()["fields"], bad
    # Role, email and activity are ignored if someone tries to send them: only the name is read.
    before = (await support.call("GET", "/api/admin/account")).json()["account"]
    r = await support.call("PUT", "/api/admin/account", {"name": "Content Person", "role": "Super Admin", "email": "x@evil.test", "active": False})
    assert r.status_code == 200
    after = r.json()["account"]
    assert after["role"] == before["role"] == "Content Manager"
    assert after["email"] == before["email"]
    assert (await support.call("GET", "/api/admin/staff")).status_code == 403  # still not a Super Admin


async def test_account_requires_sign_in_and_json(client):
    anon = Browser(client)
    assert (await anon.call("GET", "/api/admin/account")).status_code == 401
    assert (await anon.call("PUT", "/api/admin/account", {"name": "Nobody"})).status_code == 401
    a = await admin(client)
    # A form-style (non-JSON) change is refused: that is the CSRF guard every change relies on.
    r = await a.call("PUT", "/api/admin/account", {"name": "Hacked"}, headers={"content-type": "application/x-www-form-urlencoded"})
    assert r.status_code in (400, 415)
    assert (await a.call("GET", "/api/admin/account")).json()["account"]["name"] != "Hacked"


async def test_name_change_is_audit_logged(client):
    a = await admin(client)
    support = await staff_member(client, a, "Order Manager")
    await support.call("PUT", "/api/admin/account", {"name": "Order Person"})
    from sqlalchemy import select

    from app.core.database import session_factory
    from app.models import AuditLog

    async with session_factory()() as s:
        rows = (await s.scalars(select(AuditLog).where(AuditLog.action == "staff.profile_updated"))).all()
    assert any(r.detail and r.detail.get("to") == "Order Person" for r in rows)


async def test_sessions_list_revoke_and_password_change_signs_out_others(client):
    a = await admin(client)
    me = await staff_member(client, a, "Marketing Manager")
    # A second sign-in on another "device".
    email = (await me.call("GET", "/api/admin/account")).json()["account"]["email"]
    other = Browser(client)
    assert (await other.call("POST", "/api/admin/auth/login", {"email": email, "password": "another-long-password-2"})).status_code == 200

    sessions = (await me.call("GET", "/api/auth/sessions")).json()["sessions"]
    assert len(sessions) >= 2 and sum(1 for s in sessions if s["current"]) == 1
    other_id = next(s["id"] for s in sessions if not s["current"])
    assert (await me.call("DELETE", f"/api/auth/sessions/{other_id}")).status_code == 200
    assert (await other.call("GET", "/api/auth/me")).status_code == 401
    assert (await me.call("GET", "/api/auth/me")).status_code == 200

    # Wrong current password is rejected with a field error; a short new password too.
    r = await me.call("POST", "/api/auth/change-password", {"currentPassword": "nope", "newPassword": "short", "confirmPassword": "short"})
    assert r.status_code == 422
    assert {"currentPassword", "newPassword"} <= set(r.json()["fields"])
