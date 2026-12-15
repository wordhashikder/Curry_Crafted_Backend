"""Unified authentication: one login for every role, wrong-portal handling, Bearer tokens, sessions and password recovery."""

import asyncio
import os
import re
import uuid
from urllib.parse import parse_qs, urlsplit

import asyncpg
import pytest
from alembic.config import Config

from alembic import command
from app.core import ratelimit
from app.services import mailer
from app.services.settings import SiteSettings, override_site_settings
from tests.conftest import TEST_URL
from tests.helpers import Browser, app_client, cookie_ops
from tests.test_products import EMAIL, INITIAL, NEW, _unlock

CUSTOMER = "demo@currycrafted.test"
CUSTOMER_PASSWORD = "Curry1234!"
PG_URL = TEST_URL.replace("postgresql+asyncpg://", "postgresql://", 1)
ROOT = os.path.join(os.path.dirname(__file__), "..")


@pytest.fixture
async def client():
    async with app_client() as c:
        yield c


@pytest.fixture(autouse=True)
def frozen_off():
    override_site_settings(SiteSettings(frozen_range_enabled=False))
    yield


@pytest.fixture
async def outbox(monkeypatch):
    """Captures the emails the API would send."""
    sent: list[dict] = []

    async def fake_send(to: str, subject: str, text: str, html: str | None = None) -> bool:
        sent.append({"to": to, "subject": subject, "text": text, "html": html})
        return True

    monkeypatch.setattr(mailer, "send_email", fake_send)
    monkeypatch.setattr(mailer, "configured", lambda: True)
    return sent


def token_from(email: dict) -> tuple[str, str]:
    link = re.search(r"https?://\S+", email["text"]).group(0)
    parts = urlsplit(link)
    return f"{parts.scheme}://{parts.netloc}", parse_qs(parts.query)["token"][0]


async def staff_login(client, body_extra: dict | None = None) -> tuple[Browser, dict]:
    """Signs the Super Admin in through the unified endpoint, whichever password earlier tests left."""
    ratelimit.reset()
    await _unlock()
    b = Browser(client)
    for password in (NEW, INITIAL):
        r = await b.call("POST", "/api/auth/login", {"email": EMAIL, "password": password, **(body_extra or {})})
        if r.status_code == 200:
            if password == INITIAL:
                ok = await b.call("POST", "/api/auth/change-password", {"currentPassword": INITIAL, "newPassword": NEW, "confirmPassword": NEW})
                assert ok.status_code == 200, ok.json()
                r = await b.call("POST", "/api/auth/login", {"email": EMAIL, "password": NEW, **(body_extra or {})})
            return b, r.json()
    raise AssertionError("could not sign in as staff")


async def new_customer(client) -> tuple[Browser, str]:
    email = f"reset-{uuid.uuid4().hex[:8]}@currycrafted.test"
    b = Browser(client)
    r = await b.call(
        "POST", "/api/auth/register", {"name": "Reset Tester", "email": email, "phone": "07123456789", "password": "first-password", "confirmPassword": "first-password"}
    )
    assert r.status_code == 200, r.json()
    return b, email


async def test_one_login_detects_customer_and_staff(client):
    ratelimit.reset()
    c = Browser(client)
    r = await c.call("POST", "/api/auth/login", {"email": CUSTOMER.upper(), "password": CUSTOMER_PASSWORD})
    assert r.status_code == 200
    body = r.json()
    assert body["principal"]["kind"] == "customer" and body["principal"]["role"] == "Customer" and body["principal"]["portal"] == "storefront"
    assert body["user"]["email"] == CUSTOMER and "staff" not in body and body["principal"]["capabilities"] == []
    assert [o["name"] for o in cookie_ops(r)] == ["cc_session"]

    s, data = await staff_login(client)
    assert data["principal"]["kind"] == "staff" and data["principal"]["role"] == "Super Admin" and data["principal"]["portal"] == "dashboard"
    assert "manage_products" in data["principal"]["capabilities"] and data["staff"]["email"] == EMAIL and "user" not in data
    me = (await s.call("GET", "/api/auth/me")).json()
    assert me["principal"]["role"] == "Super Admin"
    assert (await c.call("GET", "/api/auth/me")).json()["principal"]["email"] == CUSTOMER


async def test_wrong_credentials_are_generic_and_anonymous_me_is_401(client):
    ratelimit.reset()
    b = Browser(client)
    bad_customer = await b.call("POST", "/api/auth/login", {"email": CUSTOMER, "password": "nope"})
    unknown = await b.call("POST", "/api/auth/login", {"email": "who@currycrafted.test", "password": "nope"})
    assert bad_customer.status_code == unknown.status_code == 401 and bad_customer.json() == unknown.json()
    assert (await b.call("POST", "/api/auth/login", {"email": "x", "password": ""})).status_code == 422
    assert (await b.call("POST", "/api/auth/login", {"email": CUSTOMER, "password": CUSTOMER_PASSWORD, "audience": "nowhere"})).status_code == 400
    assert (await Browser(client).call("GET", "/api/auth/me")).status_code == 401


async def test_wrong_portal_is_explained_and_creates_no_session(client):
    ratelimit.reset()
    await _unlock()
    b = Browser(client)
    staff_on_site = None
    for password in (NEW, INITIAL):
        staff_on_site = await b.call("POST", "/api/auth/login", {"email": EMAIL, "password": password, "audience": "storefront"})
        if staff_on_site.status_code == 403:
            break
    assert staff_on_site.status_code == 403
    assert staff_on_site.json()["code"] == "wrong_portal" and staff_on_site.json()["portal"] == "dashboard"
    assert cookie_ops(staff_on_site) == [] and b.jar == {}

    customer_on_dashboard = await b.call("POST", "/api/auth/login", {"email": CUSTOMER, "password": CUSTOMER_PASSWORD, "audience": "dashboard"})
    assert customer_on_dashboard.status_code == 403 and customer_on_dashboard.json()["portal"] == "storefront"
    assert cookie_ops(customer_on_dashboard) == [] and b.jar == {}
    # The old dashboard endpoint behaves the same: customers are told where to go.
    legacy = await b.call("POST", "/api/admin/auth/login", {"email": CUSTOMER, "password": CUSTOMER_PASSWORD})
    assert legacy.status_code == 403 and legacy.json()["code"] == "wrong_portal"
    # Each website accepts its own role.
    assert (await b.call("POST", "/api/auth/login", {"email": CUSTOMER, "password": CUSTOMER_PASSWORD, "audience": "storefront"})).status_code == 200


async def test_staff_lockout_applies_to_the_unified_login(client):
    ratelimit.reset()
    await _unlock()
    b = Browser(client)
    for _ in range(5):
        assert (await b.call("POST", "/api/auth/login", {"email": EMAIL, "password": "wrong-password"}, headers={"x-forwarded-for": "198.51.100.7"})).status_code in (401, 429)
        ratelimit.reset()
    locked = await b.call("POST", "/api/auth/login", {"email": EMAIL, "password": NEW})
    assert locked.status_code == 429
    await _unlock()


async def test_bearer_token_authenticates_customer_and_staff_routes(client):
    ratelimit.reset()
    anon = Browser(client)
    r = await anon.call("POST", "/api/auth/login", {"email": CUSTOMER, "password": CUSTOMER_PASSWORD, "client": "api"})
    assert r.status_code == 200 and cookie_ops(r) == []
    token = r.json()["accessToken"]
    assert r.json()["tokenType"] == "bearer" and r.json()["expiresIn"] > 0
    auth = {"authorization": f"Bearer {token}"}
    assert (await Browser(client).call("GET", "/api/account/orders", headers=auth)).status_code == 200
    assert (await Browser(client).call("GET", "/api/auth/me", headers=auth)).json()["principal"]["kind"] == "customer"
    # A customer token never opens the dashboard, and a made-up token opens nothing.
    assert (await Browser(client).call("GET", "/api/admin/dashboard", headers=auth)).status_code == 401
    assert (await Browser(client).call("GET", "/api/account/orders", headers={"authorization": "Bearer " + "0" * 64})).status_code == 401

    _, _ = await staff_login(client)
    ratelimit.reset()
    s = await anon.call("POST", "/api/auth/login", {"email": EMAIL, "password": NEW, "client": "api"})
    staff_auth = {"authorization": f"Bearer {s.json()['accessToken']}"}
    assert (await Browser(client).call("GET", "/api/admin/dashboard", headers=staff_auth)).status_code == 200
    assert (await Browser(client).call("GET", "/api/account/orders", headers=staff_auth)).status_code == 401


async def test_oauth_token_endpoint_for_the_docs_authorize_button(client):
    ratelimit.reset()
    r = await client.post(
        "/api/v1/auth/token",
        content=f"grant_type=password&username={CUSTOMER}&password=Curry1234%21&client_id=storefront",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert r.status_code == 200 and r.json()["token_type"] == "bearer" and r.headers.get_list("set-cookie") == []
    me = await client.get("/api/v1/auth/me", headers={"authorization": f"Bearer {r.json()['access_token']}"})
    assert me.json()["principal"]["email"] == CUSTOMER
    bad = await client.post("/api/v1/auth/token", content="username=nobody%40currycrafted.test&password=x", headers={"content-type": "application/x-www-form-urlencoded"})
    assert bad.status_code == 401


async def test_refresh_rotates_the_session_and_logout_ends_it(client):
    ratelimit.reset()
    b = Browser(client)
    await b.call("POST", "/api/auth/login", {"email": CUSTOMER, "password": CUSTOMER_PASSWORD})
    old_cookie = b.jar["cc_session"]
    r = await b.call("POST", "/api/auth/refresh", {})
    assert r.status_code == 200 and b.jar["cc_session"] != old_cookie
    stale = Browser(client)
    stale.jar["cc_session"] = old_cookie
    assert (await stale.call("GET", "/api/auth/me")).status_code == 401
    assert (await b.call("GET", "/api/auth/me")).status_code == 200
    out = await b.call("POST", "/api/auth/logout", {})
    assert out.status_code == 200 and out.json()["principal"] is None and out.json()["user"] is None
    assert (await b.call("GET", "/api/auth/me")).status_code == 401
    assert (await Browser(client).call("POST", "/api/auth/refresh", {})).status_code == 401


async def test_sessions_list_revoke_and_sign_out_everywhere(client):
    ratelimit.reset()
    a, b = Browser(client), Browser(client)
    for br in (a, b):
        await br.call("POST", "/api/auth/login", {"email": CUSTOMER, "password": CUSTOMER_PASSWORD})
    listing = (await a.call("GET", "/api/auth/sessions")).json()["sessions"]
    assert len(listing) >= 2 and sum(1 for s in listing if s["current"]) == 1
    other = next(s for s in listing if not s["current"])
    assert "token" not in str(other).lower()
    # Revoke the other device: it is signed out, this one isn't.
    victim = Browser(client)
    victim.jar["cc_session"] = b.jar["cc_session"]
    target = next(s for s in (await b.call("GET", "/api/auth/sessions")).json()["sessions"] if s["current"])
    assert (await a.call("DELETE", f"/api/auth/sessions/{target['id']}")).status_code == 200
    assert (await victim.call("GET", "/api/auth/me")).status_code == 401
    assert (await a.call("GET", "/api/auth/me")).status_code == 200
    assert (await a.call("DELETE", "/api/auth/sessions/deadbeefdeadbeef")).status_code == 404
    out = await a.call("POST", "/api/auth/logout-all", {})
    assert out.status_code == 200
    assert (await a.call("GET", "/api/auth/me")).status_code == 401


async def test_change_password_for_customers_and_old_route_still_works(client):
    ratelimit.reset()
    b, email = await new_customer(client)
    other = Browser(client)
    await other.call("POST", "/api/auth/login", {"email": email, "password": "first-password"})
    bad = await b.call("POST", "/api/auth/change-password", {"currentPassword": "wrong", "newPassword": "second-password", "confirmPassword": "second-password"})
    assert bad.status_code == 422 and "currentPassword" in bad.json()["fields"]
    short = await b.call("POST", "/api/auth/change-password", {"currentPassword": "first-password", "newPassword": "short", "confirmPassword": "short"})
    assert short.status_code == 422
    ok = await b.call("POST", "/api/auth/change-password", {"currentPassword": "first-password", "newPassword": "second-password", "confirmPassword": "second-password"})
    assert ok.status_code == 200
    assert (await other.call("GET", "/api/auth/me")).status_code == 401  # other devices signed out
    assert (await b.call("GET", "/api/auth/me")).status_code == 200
    legacy = await b.call("POST", "/api/account/password", {"currentPassword": "second-password", "newPassword": "third-password"})
    assert legacy.status_code == 200
    assert (await Browser(client).call("POST", "/api/auth/login", {"email": email, "password": "third-password"})).status_code == 200


async def test_forgot_and_reset_password_for_a_customer(client, outbox):
    ratelimit.reset()
    _b, email = await new_customer(client)
    signed_in_elsewhere = Browser(client)
    await signed_in_elsewhere.call("POST", "/api/auth/login", {"email": email, "password": "first-password"})

    unknown = await Browser(client).call("POST", "/api/auth/forgot-password", {"email": "nobody@currycrafted.test"})
    known = await Browser(client).call("POST", "/api/auth/forgot-password", {"email": email.upper()})
    assert unknown.status_code == known.status_code == 200 and unknown.json() == known.json()
    assert len(outbox) == 1 and outbox[0]["to"] == email and "Reset your Curry Crafted password" == outbox[0]["subject"]
    base, token = token_from(outbox[0])
    assert base == "http://localhost:3000" and len(token) == 64 and token not in str(known.json())

    # A second request straight away is absorbed (no email flood).
    await Browser(client).call("POST", "/api/auth/forgot-password", {"email": email})
    assert len(outbox) == 1

    weak = await Browser(client).call("POST", "/api/auth/reset-password", {"token": token, "password": "short", "confirmPassword": "short"})
    assert weak.status_code == 422 and "password" in weak.json()["fields"]
    mismatch = await Browser(client).call("POST", "/api/auth/reset-password", {"token": token, "password": "brand-new-password", "confirmPassword": "different-password"})
    assert mismatch.status_code == 422 and "confirmPassword" in mismatch.json()["fields"]
    junk = await Browser(client).call("POST", "/api/auth/reset-password", {"token": "f" * 64, "password": "brand-new-password", "confirmPassword": "brand-new-password"})
    assert junk.status_code == 400 and junk.json()["code"] == "invalid_token"

    ok = await Browser(client).call("POST", "/api/auth/reset-password", {"token": token, "password": "brand-new-password", "confirmPassword": "brand-new-password"})
    assert ok.status_code == 200 and ok.json() == {"reset": True}
    assert (await signed_in_elsewhere.call("GET", "/api/auth/me")).status_code == 401  # everyone signed out
    assert (await Browser(client).call("POST", "/api/auth/login", {"email": email, "password": "first-password"})).status_code == 401
    assert (await Browser(client).call("POST", "/api/auth/login", {"email": email, "password": "brand-new-password"})).status_code == 200
    reuse = await Browser(client).call("POST", "/api/auth/reset-password", {"token": token, "password": "another-password-1", "confirmPassword": "another-password-1"})
    assert reuse.status_code == 400 and reuse.json()["code"] == "invalid_token"


async def test_expired_reset_link_is_refused(client, outbox):
    ratelimit.reset()
    _, email = await new_customer(client)
    await Browser(client).call("POST", "/api/auth/forgot-password", {"email": email})
    _, token = token_from(outbox[0])
    conn = await asyncpg.connect(PG_URL)
    try:
        await conn.execute("UPDATE password_resets SET expires_at = now() - interval '1 minute' WHERE kind = 'customer'")
    finally:
        await conn.close()
    r = await Browser(client).call("POST", "/api/auth/reset-password", {"token": token, "password": "brand-new-password", "confirmPassword": "brand-new-password"})
    assert r.status_code == 400 and r.json()["code"] == "invalid_token"


async def test_staff_reset_goes_to_the_dashboard_with_the_longer_minimum(client, outbox, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setenv("DASHBOARD_URL", "https://dash.example.test/")
    get_settings.cache_clear()
    try:
        await staff_login(client)  # make sure the account has its final password
        ratelimit.reset()
        conn = await asyncpg.connect(PG_URL)
        await conn.execute("DELETE FROM password_resets")
        r = await Browser(client).call("POST", "/api/auth/forgot-password", {"email": EMAIL})
        assert r.status_code == 200 and len(outbox) == 1
        base, token = token_from(outbox[0])
        assert base == "https://dash.example.test"
        short = await Browser(client).call("POST", "/api/auth/reset-password", {"token": token, "password": "elevenchars", "confirmPassword": "elevenchars"})
        assert short.status_code == 422  # staff need 12+
        temp = "temporary-staff-pass"
        assert (await Browser(client).call("POST", "/api/auth/reset-password", {"token": token, "password": temp, "confirmPassword": temp})).status_code == 200
        assert (await Browser(client).call("POST", "/api/auth/login", {"email": EMAIL, "password": temp})).status_code == 200

        # Put the shared test account back on its usual password (the same flow, once more).
        await conn.execute("DELETE FROM password_resets")
        await Browser(client).call("POST", "/api/auth/forgot-password", {"email": EMAIL})
        _, token2 = token_from(outbox[1])
        back = await Browser(client).call("POST", "/api/auth/reset-password", {"token": token2, "password": NEW, "confirmPassword": NEW})
        assert back.status_code == 200
        await conn.close()
    finally:
        get_settings.cache_clear()
    ratelimit.reset()
    assert (await Browser(client).call("POST", "/api/auth/login", {"email": EMAIL, "password": NEW})).status_code == 200


async def test_forgot_password_is_silent_when_email_is_not_configured(client, monkeypatch):
    ratelimit.reset()
    monkeypatch.setattr(mailer, "configured", lambda: False)
    _, email = await new_customer(client)
    r = await Browser(client).call("POST", "/api/auth/forgot-password", {"email": email})
    assert r.status_code == 200 and r.json()["sent"] is True
    assert (await Browser(client).call("POST", "/api/auth/forgot-password", {"email": "not an email"})).status_code == 422


async def test_openapi_documents_one_login_and_the_security_schemes(client):
    doc = (await client.get("/api/openapi.json")).json()
    schemes = doc["components"]["securitySchemes"]
    assert "BearerAuth" in schemes and "OAuth2Password" in schemes
    assert "/api/v1/auth/login" in doc["paths"] and "/api/v1/auth/forgot-password" in doc["paths"] and "/api/v1/auth/refresh" in doc["paths"]
    assert "/api/v1/admin/auth/login" not in doc["paths"]  # old aliases are hidden
    assert doc["paths"]["/api/v1/admin/dashboard"]["get"]["security"]
    assert doc["paths"]["/api/v1/account/orders"]["get"]["security"]
    assert "security" not in doc["paths"]["/api/v1/auth/login"]["post"]
    assert {t["name"] for t in doc["tags"]} >= {"Authentication", "Customer account", "Admin"}


async def test_docs_are_off_in_production_unless_enabled(monkeypatch):
    from app.core.config import get_settings
    from app.main import create_app

    try:
        monkeypatch.setenv("APP_ENV", "production")
        get_settings.cache_clear()
        import httpx

        for flag, expected in ((None, 404), ("true", 200)):
            if flag:
                monkeypatch.setenv("API_DOCS_ENABLED", flag)
            get_settings.cache_clear()
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()), base_url="http://testserver") as c:
                assert (await c.get("/api/openapi.json")).status_code == expected
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


async def test_migration_0011_creates_and_drops_password_resets():
    cfg = Config(os.path.join(ROOT, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(ROOT, "alembic"))
    conn = await asyncpg.connect(PG_URL)
    try:
        assert await conn.fetchval("SELECT to_regclass('public.password_resets')") is not None
        await asyncio.to_thread(command.downgrade, cfg, "0010")
        assert await conn.fetchval("SELECT to_regclass('public.password_resets')") is None
        await asyncio.to_thread(command.upgrade, cfg, "head")  # leave the shared test database at the latest revision
        assert await conn.fetchval("SELECT to_regclass('public.password_resets')") is not None
        from alembic.script import ScriptDirectory

        assert await conn.fetchval("SELECT version_num FROM alembic_version") == ScriptDirectory.from_config(cfg).get_current_head()
    finally:
        await conn.close()


async def test_mailer_uses_starttls_on_587_and_implicit_tls_on_465(monkeypatch):
    """The SMTP conversation, with the network replaced by a recorder (a live mailbox can't be reached from tests)."""
    import smtplib

    from app.core.config import get_settings

    calls: list[str] = []

    class Fake:
        def __init__(self, host, port, *args, **kwargs):
            calls.append(f"connect {host}:{port} {'ssl' if self.__class__.__name__ == 'FakeSSL' else 'plain'}")

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def starttls(self, context=None):
            calls.append("starttls")

        def login(self, user, password):
            calls.append(f"login {user}")

        def send_message(self, msg):
            calls.append(f"send to {msg['To']} from {msg['From']}")

    class FakeSSL(Fake):
        pass

    monkeypatch.setattr(smtplib, "SMTP", Fake)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSSL)
    for key, value in {
        "SMTP_HOST": "smtp.example.test",
        "SMTP_PORT": "587",
        "SMTP_USERNAME": "hello@example.test",
        "SMTP_PASSWORD": "x",
        "SMTP_FROM": "Curry Crafted <hello@example.test>",
    }.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    try:
        assert mailer.configured()
        assert await mailer.send_email("a@example.test", "Hi", "text", "<p>html</p>") is True
        assert calls == ["connect smtp.example.test:587 plain", "starttls", "login hello@example.test", "send to a@example.test from Curry Crafted <hello@example.test>"]
        calls.clear()
        monkeypatch.setenv("SMTP_PORT", "465")
        get_settings.cache_clear()
        assert await mailer.send_email("a@example.test", "Hi", "text") is True
        assert calls[0] == "connect smtp.example.test:465 ssl" and "starttls" not in calls
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
