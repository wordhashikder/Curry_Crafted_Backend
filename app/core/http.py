"""Response helpers shared by every endpoint.

The JSON shapes, status codes and cookies are the ones the storefront was built against:
success bodies are plain objects, errors are {"error": "...", ...extra}.
"""

from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, unquote

from fastapi import Request
from fastapi.responses import JSONResponse

from app.core.config import get_settings


@dataclass(frozen=True)
class CookieOp:
    name: str
    value: str
    max_age: int


class ApiError(Exception):
    """Raised anywhere in a request to return {"error": message, ...extra} with the given status."""

    def __init__(self, error: str, status: int = 400, extra: dict[str, Any] | None = None, cookies: list[CookieOp] | None = None):
        super().__init__(error)
        self.error = error
        self.status = status
        self.extra = {k: v for k, v in (extra or {}).items() if v is not None}
        self.cookies = cookies or []


def invalid_fields(fields: dict[str, str], message: str = "Please check the highlighted fields.") -> ApiError:
    return ApiError(message, 422, {"fields": fields})


def is_https(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    return proto.split(",")[0].strip().lower() == "https"


def serialize_cookie(c: CookieOp, https: bool) -> str:
    embedded = get_settings().cookie_samesite.lower() == "none" and https
    attrs = [f"{c.name}={quote(c.value, safe='')}", "Path=/", f"Max-Age={c.max_age}", "HttpOnly", "SameSite=None" if embedded else "SameSite=Lax"]
    if https:
        attrs.append("Secure")
    return "; ".join(attrs)


def parse_cookies(header: str | None) -> dict[str, str]:
    jar: dict[str, str] = {}
    for part in (header or "").split(";"):
        i = part.find("=")
        if i < 1:
            continue
        name = part[:i].strip()
        raw = part[i + 1 :].strip()
        if len(raw) >= 2 and raw[0] == raw[-1] == '"':
            raw = raw[1:-1]
        jar[name] = unquote(raw)
    return jar


def respond(request: Request, data: Any, status: int = 200, cookies: list[CookieOp] | None = None) -> JSONResponse:
    res = JSONResponse(data, status_code=status, headers={"cache-control": "no-store"})
    https = is_https(request)
    for c in cookies or []:
        res.headers.append("set-cookie", serialize_cookie(c, https))
    return res
