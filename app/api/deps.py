"""Shared dependencies: the request context, JSON bodies, and signed-in customer / staff guards."""

import json
from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import Ctx
from app.core.database import get_session
from app.core.http import ApiError, parse_cookies
from app.core.permissions import allowed
from app.core.ratelimit import client_key
from app.models import Customer, Staff
from app.services.customers import current_customer
from app.services.settings import load_site_settings, load_store_config
from app.services.staff_auth import current_staff


async def get_ctx(request: Request, session: AsyncSession = Depends(get_session)) -> Ctx:
    settings = await load_site_settings(session)
    config = await load_store_config(session)
    return Ctx(session=session, settings=settings, config=config, cookies=parse_cookies(request.headers.get("cookie")), ip=client_key(request.headers))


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


async def require_customer(ctx: Ctx = Depends(get_ctx)) -> Customer:
    customer = await current_customer(ctx)
    if not customer:
        raise ApiError("Please sign in.", 401)
    return customer


def require_staff(capability: str, allow_password_change: bool = False) -> Callable[..., Coroutine[Any, Any, Staff]]:
    async def guard(ctx: Ctx = Depends(get_ctx)) -> Staff:
        staff = await current_staff(ctx)
        if not staff:
            raise ApiError("Your session has ended. Please sign in again.", 401)
        if staff.must_change_password and not allow_password_change:
            raise ApiError("Please set a new password before continuing.", 403, {"code": "password_change_required"})
        if not allowed(staff.role, capability):
            raise ApiError("Your role doesn't have access to this.", 403, {"code": "forbidden"})
        return staff

    return guard
