"""Request guards kept from the original API: same-origin writes, JSON-only POSTs, rate limits, secure cookies."""

from tests.helpers import Browser, app_client


async def test_cross_site_writes_are_refused():
    async with app_client() as c:
        b = Browser(c)
        r = await b.call("POST", "/api/postcode", {"postcode": "DY9 8DU"}, headers={"origin": "https://evil.example"})
        assert r.status_code == 403
        same = await b.call("POST", "/api/postcode", {"postcode": "DY9 8DU"}, headers={"origin": "https://shop.example", "x-forwarded-host": "shop.example"})
        assert same.status_code == 200
        allowed = await b.call("POST", "/api/postcode", {"postcode": "DY9 8DU"}, headers={"origin": "http://localhost:3000"})
        assert allowed.status_code == 200


async def test_posts_must_be_json_objects():
    async with app_client() as c:
        r = await c.post("/api/v1/postcode", content="postcode=DY9", headers={"content-type": "application/x-www-form-urlencoded"})
        assert r.status_code == 400 and r.json() == {"error": "Invalid request."}
        r = await c.post("/api/v1/postcode", content="[1]", headers={"content-type": "application/json"})
        assert r.status_code == 400


async def test_tight_rate_limit_on_login():
    async with app_client() as c:
        b = Browser(c)
        codes = [(await b.call("POST", "/api/auth/login", {"email": "x@example.test", "password": "y"}, headers={"x-forwarded-for": "203.0.113.9"})).status_code for _ in range(16)]
        assert codes[-1] == 429 and 429 not in codes[:15]


async def test_cookies_are_secure_behind_https():
    async with app_client() as c:
        r = await c.post("/api/v1/postcode", json={"postcode": "DY9 8DU"}, headers={"x-forwarded-proto": "https,http"})
        cookie = r.headers["set-cookie"]
        assert "Secure" in cookie and "HttpOnly" in cookie and "SameSite=Lax" in cookie


async def test_wrong_method_is_not_found():
    async with app_client() as c:
        r = await c.get("/api/v1/checkout")
        assert r.status_code == 404 and r.json() == {"error": "Not Found"}


async def test_internal_key_exempts_server_rendering(monkeypatch):
    from pydantic import SecretStr

    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "internal_api_key", SecretStr("k" * 32))
    async with app_client() as c:
        b = Browser(c)
        trusted = [(await b.call("GET", "/api/settings", headers={"x-internal-key": "k" * 32})).status_code for _ in range(310)]
        assert set(trusted) == {200}
        public = [(await b.call("GET", "/api/settings", headers={"x-internal-key": "wrong"})).status_code for _ in range(301)]
        assert public[-1] == 429
