"""A small cookie-keeping client around the ASGI app (cookies are handled by hand, like a browser on http)."""

import json as _json
from typing import Any

import httpx

from app.core.http import parse_cookies


class Browser:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client
        self.jar: dict[str, str] = {}

    async def call(self, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None) -> httpx.Response:
        h = {"cookie": "; ".join(f"{k}={v}" for k, v in self.jar.items())} if self.jar else {}
        if body is not None:
            h["content-type"] = "application/json"
        h.update(headers or {})
        url = path.replace("/api/", "/api/v1/", 1)
        self.client.cookies.clear()  # each Browser keeps its own jar
        r = await self.client.request(method, url, content=None if body is None else _json.dumps(body), headers=h)
        for raw in r.headers.get_list("set-cookie"):
            name_value = raw.split(";")[0]
            name = name_value.partition("=")[0]
            max_age = next((int(p.split("=")[1]) for p in raw.split("; ") if p.startswith("Max-Age=")), 1)
            if max_age > 0:
                self.jar[name] = parse_cookies(name_value)[name]
            else:
                self.jar.pop(name, None)
        return r


def cookie_ops(r: httpx.Response) -> list[dict[str, Any]]:
    ops = []
    for raw in r.headers.get_list("set-cookie"):
        name = raw.split("=")[0]
        max_age = next((int(p.split("=")[1]) for p in raw.split("; ") if p.startswith("Max-Age=")), 0)
        ops.append({"name": name, "set": max_age > 0, "maxAge": max_age})
    return ops


def app_client() -> httpx.AsyncClient:
    from app.main import create_app

    return httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()), base_url="http://testserver")
