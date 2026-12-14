"""Authentication: one sign-in for every role, sessions, and password recovery.

* ``POST /auth/login`` signs in a customer or a member of staff: the role is detected from the credentials.
* A session is an opaque token. Browsers get it in an HttpOnly cookie; API tools and mobile apps send it as
  ``Authorization: Bearer <token>`` (use ``POST /auth/token``, or ``/auth/login`` with ``"client": "api"``).
"""

import logging
from typing import Any
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, Request
from starlette.background import BackgroundTask

from app.api.deps import bearer_token, get_ctx, json_body, require_principal
from app.core.context import Ctx
from app.core.http import ApiError, CookieOp, respond
from app.services import identity, mailer
from app.services.identity import Principal

router = APIRouter(prefix="/auth")
log = logging.getLogger("app.identity")

GENERIC_RESET = "If an account exists for that email, we've sent a link to choose a new password. It works once and expires in an hour."


def _session_payload(request: Request, principal: Principal, cookie: CookieOp, *, as_token: bool) -> tuple[dict[str, Any], list[CookieOp]]:
    data: dict[str, Any] = {"principal": identity.principal_dto(principal), **identity.legacy_keys(principal)}
    if as_token:
        data.update({"accessToken": cookie.value, "tokenType": "bearer", "expiresIn": cookie.max_age})
        return data, []
    return data, [cookie]


@router.post("/login", summary="Sign in (every role)")
async def login(request: Request, ctx: Ctx = Depends(get_ctx), body: dict[str, Any] = Depends(json_body)):
    """Email + password for any account. The system detects the role (customer or a staff role) from the credentials.

    Optional body fields: `audience` (`storefront` | `dashboard`) names the website asking, so an account can't sign
    in on the wrong one (403 `wrong_portal`); `client: "api"` returns the session as `accessToken` instead of a cookie.
    """
    result = await identity.login(ctx, body)
    await ctx.session.commit()
    data, cookies = _session_payload(request, result.principal, result.cookie, as_token=body.get("client") == "api")
    return respond(request, data, cookies=cookies)


@router.post("/token", summary="OAuth2 password flow (for API tools and the docs' Authorize button)")
async def token(request: Request, ctx: Ctx = Depends(get_ctx)):
    """Form login (`username` = email, `password`). Returns a Bearer access token and sets no cookie."""
    form = {k: v[0] for k, v in parse_qs((await request.body()).decode("utf-8", "replace"), keep_blank_values=True).items()}
    client_id = form.get("client_id")
    body: dict[str, Any] = {"email": form.get("username", ""), "password": form.get("password", "")}
    if client_id in identity.PORTAL_KIND:
        body["audience"] = client_id
    result = await identity.login(ctx, body)
    await ctx.session.commit()
    return respond(request, {"access_token": result.cookie.value, "token_type": "bearer", "expires_in": result.cookie.max_age, "role": result.principal.role})


@router.post("/logout", summary="Sign out")
async def logout(request: Request, ctx: Ctx = Depends(get_ctx), _body: dict[str, Any] = Depends(json_body)):
    cookies = await identity.logout(ctx)
    await ctx.session.commit()
    return respond(request, {"principal": None, **identity.legacy_keys(None)}, cookies=cookies)


@router.get("/me", summary="The signed-in account")
async def me(request: Request, principal: Principal = Depends(require_principal)):
    return respond(request, {"principal": identity.principal_dto(principal), **identity.legacy_keys(principal)})


@router.post("/refresh", summary="Rotate the session token")
async def refresh(request: Request, ctx: Ctx = Depends(get_ctx), principal: Principal = Depends(require_principal), _body: dict[str, Any] = Depends(json_body)):
    """Replaces the current token with a new one that has a full lifetime; the old token stops working."""
    cookie = await identity.refresh(ctx, principal)
    await ctx.session.commit()
    data, cookies = _session_payload(request, principal, cookie, as_token=bearer_token(request) is not None)
    return respond(request, data, cookies=cookies)


@router.get("/sessions", summary="Where this account is signed in")
async def sessions(request: Request, ctx: Ctx = Depends(get_ctx), principal: Principal = Depends(require_principal)):
    return respond(request, {"sessions": await identity.list_sessions(ctx, principal)})


@router.delete("/sessions/{session_id}", summary="Sign one session out")
async def revoke_session(session_id: str, request: Request, ctx: Ctx = Depends(get_ctx), principal: Principal = Depends(require_principal)):
    if not await identity.revoke_session(ctx, principal, session_id):
        raise ApiError("Session not found.", 404)
    await ctx.session.commit()
    return respond(request, {"revoked": True})


@router.post("/logout-all", summary="Sign out everywhere")
async def logout_all(request: Request, ctx: Ctx = Depends(get_ctx), principal: Principal = Depends(require_principal), _body: dict[str, Any] = Depends(json_body)):
    await identity.revoke_all_sessions(ctx, principal)
    await ctx.session.commit()
    return respond(request, {"principal": None, **identity.legacy_keys(None)}, cookies=[CookieOp(identity.cookie_name(principal), "", 0)])


@router.post("/change-password", summary="Change the password (signed in)")
async def change_password(request: Request, ctx: Ctx = Depends(get_ctx), principal: Principal = Depends(require_principal), body: dict[str, Any] = Depends(json_body)):
    """`currentPassword`, `newPassword`, `confirmPassword`. Other sessions are signed out. Customers need 8+ characters, staff 12+."""
    await identity.change_password(ctx, principal, body)
    await ctx.session.commit()
    return respond(request, {"updated": True, "principal": identity.principal_dto(principal)})


@router.post("/forgot-password", summary="Email a password-reset link")
async def forgot_password(request: Request, ctx: Ctx = Depends(get_ctx), body: dict[str, Any] = Depends(json_body)):
    """Always answers the same way, so it can't be used to find out which emails have accounts."""
    messages = await identity.request_password_reset(ctx, body)
    await ctx.session.commit()
    if messages and not mailer.configured():
        log.error("password reset requested but email is not configured (SMTP_HOST / SMTP_FROM); no email was sent")
        messages = []
    response = respond(request, {"sent": True, "message": GENERIC_RESET})
    if messages:
        response.background = BackgroundTask(identity.send_all, messages)  # after the reply, so response time doesn't depend on the account
    return response


@router.post("/reset-password", summary="Choose a new password with an emailed link")
async def reset_password(request: Request, ctx: Ctx = Depends(get_ctx), body: dict[str, Any] = Depends(json_body)):
    """`token` (from the email), `password`, `confirmPassword`. The link works once; all sessions are signed out."""
    await identity.reset_password(ctx, body)
    await ctx.session.commit()
    return respond(request, {"reset": True})
