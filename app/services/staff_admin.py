"""Admin Staff & Roles: staff accounts, role changes, activation, invitations and the permission matrix.

Guard rails: you can't change your own role or deactivate yourself, and the last active Super Admin can never be demoted or
deactivated (that would lock everyone out). New accounts are invited by email (a single-use link to choose a password) or
created with a temporary password they must change at first sign-in. Deactivating someone ends their sessions at once.
"""

import logging
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, func, select

from app.core.context import Ctx
from app.core.http import ApiError, invalid_fields
from app.core.permissions import ROLES, SUPER_ADMIN, permission_matrix
from app.core.security import hash_password, new_token, token_id
from app.models import PasswordReset, Staff, StaffSession
from app.services import audit
from app.services.identity import _reset_link
from app.services.staff_auth import MIN_STAFF_PASSWORD
from app.utils.coerce import EMAIL_RE, js_trim
from app.utils.dates import iso

log = logging.getLogger("staff")
INVITE_HOURS = 72
MAX_PASSWORD = 200


def dto(s: Staff, me: Staff | None = None) -> dict[str, Any]:
    return {
        "id": s.id,
        "name": s.name,
        "email": s.email,
        "role": s.role,
        "active": s.active,
        "lastLoginAt": iso(s.last_login_at),
        "mustChangePassword": s.must_change_password,
        "createdAt": iso(s.created_at),
        "isYou": bool(me and me.id == s.id),
    }


async def overview(ctx: Ctx, me: Staff) -> dict[str, Any]:
    rows = (await ctx.session.scalars(select(Staff).order_by(Staff.active.desc(), Staff.name))).all()
    return {"staff": [dto(s, me) for s in rows], "roles": ROLES, "matrix": permission_matrix()}


async def _active_super_admins(ctx: Ctx) -> int:
    return int(await ctx.session.scalar(select(func.count()).select_from(Staff).where(Staff.role == SUPER_ADMIN, Staff.active.is_(True))) or 0)


async def _get(ctx: Ctx, staff_id: int, *, lock: bool = True) -> Staff:
    stmt = select(Staff).where(Staff.id == staff_id)
    if lock:
        stmt = stmt.with_for_update()
    s = await ctx.session.scalar(stmt)
    if not s:
        raise ApiError("That staff member no longer exists.", 404)
    return s


def _invite_email(name: str, link: str, role: str) -> tuple[str, str, str]:
    first = (name.split() or ["there"])[0]
    subject = "You've been added to the Curry Crafted staff dashboard"
    plain = (
        f"Hello {first},\n\nYou now have a {role} account on the Curry Crafted staff dashboard.\n\n"
        f"Choose your password here (the link works once and expires in {INVITE_HOURS // 24} days):\n{link}\n\nCurry Crafted"
    )
    html = f"""<div style="font-family:Arial,Helvetica,sans-serif;background:#f6f1e7;padding:32px 16px;color:#1f2a24">
<table role="presentation" width="100%" style="max-width:520px;margin:0 auto;background:#ffffff;border-radius:16px;padding:32px"><tr><td>
<p style="margin:0 0 4px;font-size:12px;letter-spacing:.14em;text-transform:uppercase;color:#a07a2c">Curry Crafted</p>
<h1 style="margin:0 0 16px;font-size:24px;color:#0f2418">Welcome to the team</h1>
<p style="margin:0 0 16px;line-height:1.6">Hello {first}, you now have a <b>{role}</b> account on the Curry Crafted staff dashboard.</p>
<p style="margin:0 0 24px"><a href="{link}" style="display:inline-block;background:#0f2418;color:#ffffff;text-decoration:none;padding:14px 26px;border-radius:999px;font-weight:bold">Choose your password</a></p>
<p style="margin:0;font-size:13px;line-height:1.6;color:#5b6660">The link works once and expires in {INVITE_HOURS // 24} days. Button not working? Paste this address into your browser:<br><span style="word-break:break-all">{link}</span></p>
</td></tr></table></div>"""
    return subject, plain, html


async def _issue_invite(ctx: Ctx, s: Staff) -> tuple[str, str, str, str] | None:
    token = new_token()
    link = _reset_link("staff", token)
    if link is None:
        log.error("staff invite not emailed: DASHBOARD_URL is not set")
        return None
    ctx.session.add(PasswordReset(token_hash=token_id(token), kind="staff", principal_id=s.id, expires_at=ctx.now + timedelta(hours=INVITE_HOURS)))
    subject, plain, html = _invite_email(s.name, link, s.role)
    return s.email, subject, plain, html


async def create(ctx: Ctx, me: Staff, body: dict[str, Any]) -> tuple[dict[str, Any], tuple[str, str, str, str] | None]:
    name = js_trim(body["name"])[:120] if isinstance(body.get("name"), str) else ""
    email = js_trim(body["email"]).lower()[:200] if isinstance(body.get("email"), str) else ""
    role = body.get("role")
    password = body.get("temporaryPassword") if isinstance(body.get("temporaryPassword"), str) else ""
    fields: dict[str, str] = {}
    if len(name) < 2:
        fields["name"] = "Enter their full name."
    if not EMAIL_RE.match(email):
        fields["email"] = "Enter a valid email address."
    elif await ctx.session.scalar(select(Staff.id).where(func.lower(Staff.email) == email)):
        fields["email"] = "A staff account with this email already exists."
    if role not in ROLES:
        fields["role"] = "Choose a role."
    if password:
        if len(password) < MIN_STAFF_PASSWORD:
            fields["temporaryPassword"] = f"Use at least {MIN_STAFF_PASSWORD} characters."
        elif len(password) > MAX_PASSWORD:
            fields["temporaryPassword"] = "That password is too long."
    if fields:
        raise invalid_fields(fields)
    # Without a temporary password the account starts with an unguessable one nobody knows; the invite link sets the real one.
    s = Staff(name=name, email=email, role=str(role), password_hash=hash_password(password or new_token()), active=True, must_change_password=True)
    ctx.session.add(s)
    await ctx.session.flush()
    await ctx.session.refresh(s)
    audit.record(ctx, me.id, "staff.create", email, {"role": role, "method": "temporary_password" if password else "invite"})
    return dto(s, me), (None if password else await _issue_invite(ctx, s))


async def resend_invite(ctx: Ctx, me: Staff, staff_id: int) -> tuple[dict[str, Any], tuple[str, str, str, str] | None]:
    s = await _get(ctx, staff_id)
    if not s.active:
        raise ApiError("Activate this account before sending an invitation.", 409)
    audit.record(ctx, me.id, "staff.invite", s.email)
    return dto(s, me), await _issue_invite(ctx, s)


async def set_role(ctx: Ctx, me: Staff, staff_id: int, role: Any) -> dict[str, Any]:
    if role not in ROLES:
        raise invalid_fields({"role": "Choose a role."})
    s = await _get(ctx, staff_id)
    if s.id == me.id:
        raise ApiError("You can't change your own role. Ask another Super Admin.", 409)
    if s.role == SUPER_ADMIN and role != SUPER_ADMIN and s.active and await _active_super_admins(ctx) <= 1:
        raise ApiError("There must always be at least one active Super Admin.", 409)
    if s.role != role:
        before = s.role
        s.role = str(role)
        await ctx.session.execute(delete(StaffSession).where(StaffSession.staff_id == s.id))  # new permissions apply from the next sign-in
        audit.record(ctx, me.id, "staff.role", s.email, {"from": before, "to": role})
    return dto(s, me)


async def set_active(ctx: Ctx, me: Staff, staff_id: int, active: Any) -> dict[str, Any]:
    if not isinstance(active, bool):
        raise ApiError("Invalid value.", 422)
    s = await _get(ctx, staff_id)
    if s.id == me.id:
        raise ApiError("You can't deactivate your own account.", 409)
    if not active and s.role == SUPER_ADMIN and s.active and await _active_super_admins(ctx) <= 1:
        raise ApiError("There must always be at least one active Super Admin.", 409)
    if s.active != active:
        s.active = active
        if not active:
            await ctx.session.execute(delete(StaffSession).where(StaffSession.staff_id == s.id))
        audit.record(ctx, me.id, "staff.activate" if active else "staff.deactivate", s.email)
    return dto(s, me)
