"""Admin API: staff sign-in, forced password change, permissions, Frozen range switch, dashboard and media."""

import pytest

from app.services.settings import override_site_settings
from tests.helpers import Browser, app_client

EMAIL = "zade@currycraft.com"
INITIAL = "test-initial-password"
NEW = "a-much-longer-passphrase"


@pytest.fixture
async def client():
    async with app_client() as c:
        yield c


async def sign_in(client, password: str) -> Browser:
    b = Browser(client)
    r = await b.call("POST", "/api/admin/auth/login", {"email": EMAIL, "password": password})
    assert r.status_code == 200, r.json()
    return b


async def test_everything_needs_a_session(client):
    anon = Browser(client)
    for method, path, body in [
        ("GET", "/api/admin/dashboard", None),
        ("GET", "/api/admin/settings/frozen-range", None),
        ("PUT", "/api/admin/settings/frozen-range", {"enabled": True}),
        ("GET", "/api/admin/auth/me", None),
    ]:
        assert (await anon.call(method, path, body)).status_code == 401


async def test_login_errors_are_generic(client):
    b = Browser(client)
    wrong = await b.call("POST", "/api/admin/auth/login", {"email": EMAIL, "password": "nope"})
    unknown = await b.call("POST", "/api/admin/auth/login", {"email": "who@currycraft.com", "password": "nope"})
    assert wrong.status_code == unknown.status_code == 401 and wrong.json() == unknown.json()
    assert (await b.call("POST", "/api/admin/auth/login", {"email": "x", "password": ""})).status_code == 422


async def test_forced_password_change_then_frozen_switch(client):
    b = await sign_in(client, INITIAL)
    me = (await b.call("GET", "/api/admin/auth/me")).json()["staff"]
    assert me["mustChangePassword"] is True and me["role"] == "Super Admin"
    blocked = await b.call("GET", "/api/admin/dashboard")
    assert blocked.status_code == 403 and blocked.json()["code"] == "password_change_required"

    weak = await b.call("POST", "/api/admin/auth/password", {"currentPassword": INITIAL, "newPassword": "short", "confirmPassword": "short"})
    assert weak.status_code == 422 and "newPassword" in weak.json()["fields"]
    same = await b.call("POST", "/api/admin/auth/password", {"currentPassword": INITIAL, "newPassword": INITIAL, "confirmPassword": INITIAL})
    assert same.status_code == 422
    ok = await b.call("POST", "/api/admin/auth/password", {"currentPassword": INITIAL, "newPassword": NEW, "confirmPassword": NEW})
    assert ok.status_code == 200 and ok.json()["staff"]["mustChangePassword"] is False

    override_site_settings(None)  # read the real database value
    public = Browser(client)
    assert (await public.call("GET", "/api/settings")).json()["settings"]["frozenRangeEnabled"] is False
    r = await b.call("PUT", "/api/admin/settings/frozen-range", {"enabled": True})
    assert r.status_code == 200 and r.json()["state"]["enabled"] is True and r.json()["state"]["updatedBy"] == "Zade"
    from app.services.settings import clear_cache

    clear_cache()
    assert (await public.call("GET", "/api/settings")).json()["settings"]["frozenRangeEnabled"] is True
    assert (await b.call("PUT", "/api/admin/settings/frozen-range", {"enabled": "yes"})).status_code == 422
    assert (await b.call("PUT", "/api/admin/settings/frozen-range", {"enabled": False})).json()["state"]["enabled"] is False

    dash = (await b.call("GET", "/api/admin/dashboard")).json()
    assert dash["counts"]["totalOrders"] >= 3 and len(dash["revenue"]) == 14

    # Old password no longer works; logout ends the session.
    assert (await Browser(client).call("POST", "/api/admin/auth/login", {"email": EMAIL, "password": INITIAL})).status_code == 401
    assert (await b.call("POST", "/api/admin/auth/logout", {})).status_code == 200
    assert (await b.call("GET", "/api/admin/auth/me")).status_code == 401


async def test_media_upload_validation(client, monkeypatch):
    b = await sign_in(client, NEW)
    files = {"file": ("x.txt", b"not an image", "text/plain")}
    jar = {"cookie": "; ".join(f"{k}={v}" for k, v in b.jar.items())}
    r = await client.post("/api/v1/admin/media", files=files, headers=jar)
    assert r.status_code == 415
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
    r = await client.post("/api/v1/admin/media", files={"file": ("a.png", png, "image/png")}, headers=jar)
    assert r.status_code == 503  # CLOUDINARY_URL is blank in tests

    from app.services import media

    monkeypatch.setattr(
        media,
        "upload",
        lambda data, mime, folder=None, public_id=None: {
            "public_id": "curry-crafted/uploads/abc",
            "secure_url": "https://res.cloudinary.com/demo/image/upload/abc.png",
            "resource_type": "image",
            "format": "png",
            "bytes": len(data),
            "width": 1,
            "height": 1,
        },
    )
    r = await client.post("/api/v1/admin/media", files={"file": ("a.png", png, "image/png")}, headers=jar)
    assert r.status_code == 201 and r.json()["media"]["url"].startswith("https://res.cloudinary.com/")
    assert (await b.call("GET", "/api/admin/media")).json()["media"][0]["publicId"] == "curry-crafted/uploads/abc"


async def test_lockout_after_repeated_failures(client):
    b = Browser(client)
    for _ in range(5):
        assert (await b.call("POST", "/api/admin/auth/login", {"email": EMAIL, "password": "wrong-password"})).status_code == 401
    from app.core import ratelimit

    ratelimit.reset()
    locked = await b.call("POST", "/api/admin/auth/login", {"email": EMAIL, "password": NEW})
    assert locked.status_code == 429
