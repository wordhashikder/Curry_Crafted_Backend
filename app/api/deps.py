"""Shared dependencies: the request context, JSON bodies, and signed-in customer / staff guards."""

import json
from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer, OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import Ctx
from app.core.database import get_session
from app.core.http import ApiError, parse_cookies
from app.core.permissions import allowed
from app.core.ratelimit import client_key
from app.models import Customer, Staff
from app.services.customers import SESSION_COOKIE, current_customer
from app.services.identity import Principal, current_principal
from app.services.settings import load_site_settings, load_store_config
from app.services.staff_auth import ADMIN_SESSION_COOKIE, current_staff

# These make the interactive API docs show a lock on protected endpoints and an Authorize button.
# They don't authenticate anything themselves: get_ctx reads the token below.
bearer_scheme = HTTPBearer(auto_error=False, scheme_name="BearerAuth", description='Session token from POST /auth/login (with "client": "api") or POST /auth/token.')
oauth2_scheme = OAuth2PasswordBearer(
    tokenUrl="/api/v1/auth/token",
    auto_error=False,
    scheme_name="OAuth2Password",
    description="Sign in with email (username) and password. client_id is optional: storefront | dashboard.",
)


def bearer_token(request: Request) -> str | None:
    scheme, _, credentials = (request.headers.get("authorization") or "").partition(" ")
    token = credentials.strip()
    return token if scheme.lower() == "bearer" and 16 <= len(token) <= 200 else None


async def get_ctx(request: Request, session: AsyncSession = Depends(get_session)) -> Ctx:
    settings = await load_site_settings(session)
    config = await load_store_config(session)
    cookies = parse_cookies(request.headers.get("cookie"))
    token = bearer_token(request)
    if token:
        # An explicit Authorization header wins over cookies. Customer and staff sessions live in separate tables
        # looked up by the token's hash, so the token only ever matches the kind of account it was issued to.
        cookies[SESSION_COOKIE] = token
        cookies[ADMIN_SESSION_COOKIE] = token
    return Ctx(session=session, settings=settings, config=config, cookies=cookies, ip=client_key(request.headers))


async def json_body(request: Request) -> dict[str, Any]:
    """State-changing requests must be a JSON object. Browsers can't send a cross-site JSON POST without a CORS
    preflight (which is never approved), so this doubles as CSRF protection."""
    if "application/json" not in (request.headers.get("content-type") or "").lower():
        raise ApiError("Invalid request.", 400)
    try:
        body = json.loads(await request.body() or b"null")
    except ValueError:
        raise ApiError("Invalid request.", 400) from None
    if not isinstance(body, dict):
        raise ApiError("Invalid request.", 400)
    return body


async def require_principal(
    ctx: Ctx = Depends(get_ctx),
    _bearer: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    _oauth: str | None = Depends(oauth2_scheme),
) -> Principal:
    """Any signed-in account, customer or staff."""
    principal = await current_principal(ctx)
    if not principal:
        raise ApiError("Please sign in.", 401)
    return principal


async def require_customer(
    ctx: Ctx = Depends(get_ctx),
    _bearer: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    _oauth: str | None = Depends(oauth2_scheme),
) -> Customer:
    customer = await current_customer(ctx)
    if not customer:
        raise ApiError("Please sign in.", 401)
    return customer


def require_staff(capability: str, allow_password_change: bool = False) -> Callable[..., Coroutine[Any, Any, Staff]]:
    async def guard(
        ctx: Ctx = Depends(get_ctx),
        _bearer: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
        _oauth: str | None = Depends(oauth2_scheme),
    ) -> Staff:
        staff = await current_staff(ctx)
        if not staff:
            raise ApiError("Your session has ended. Please sign in again.", 401)
        if staff.must_change_password and not allow_password_change:
            raise ApiError("Please set a new password before continuing.", 403, {"code": "password_change_required"})
        if not allowed(staff.role, capability):
            raise ApiError("Your role doesn't have access to this.", 403, {"code": "forbidden"})
        return staff

    return guard
