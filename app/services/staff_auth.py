"""Staff sign-in for the admin dashboard: Argon2 passwords, server-side sessions, lockout, forced password change."""

from datetime import timedelta
from typing import Any

from sqlalchemy import delete, func, select

from app.core.context import Ctx
from app.core.http import ApiError, CookieOp, invalid_fields
from app.core.security import hash_password, needs_rehash, new_token, token_id, verify_password
from app.models import Staff, StaffSession
from app.services import audit
from app.utils.coerce import EMAIL_RE, Json, text
from app.utils.dates import iso

ADMIN_SESSION_COOKIE = "cc_admin_session"
SESSION_HOURS = 8
MAX_FAILED = 5
LOCK_MINUTES = 15
MIN_STAFF_PASSWORD = 12
LOGIN_ERROR = "That email and password don't match a staff account."


def staff_dto(s: Staff) -> dict[str, Any]:
    return {"id": s.id, "name": s.name, "email": s.email, "role": s.role, "mustChangePassword": s.must_change_password, "lastLoginAt": iso(s.last_login_at)}


async def current_staff(ctx: Ctx) -> Staff | None:
    if "staff" in ctx.cache:
        return ctx.cache["staff"]
    staff = None
    token = ctx.cookies.get(ADMIN_SESSION_COOKIE)
    if token:
        row = await ctx.session.get(StaffSession, token_id(token))
        if row and row.expires_at > ctx.now:
            s = await ctx.session.get(Staff, row.staff_id)
            staff = s if s and s.active else None
    ctx.cache["staff"] = staff
    return staff


async def login(ctx: Ctx, body: Json) -> tuple[Staff, CookieOp]:
    email = text(body.get("email"), 200).lower()
    password = body.get("password") if isinstance(body.get("password"), str) else ""
    fields: dict[str, str] = {}
    if not EMAIL_RE.match(email):
        fields["email"] = "Enter your work email address."
    if not password:
        fields["password"] = "Enter your password."
    if fields:
        raise invalid_fields(fields)

    staff = await ctx.session.scalar(select(Staff).where(func.lower(Staff.email) == email).with_for_update())
    if staff and staff.locked_until and staff.locked_until > ctx.now:
        raise ApiError("Too many failed attempts. Try again in a few minutes.", 429)
    if not verify_password(password, staff.password_hash if staff else None) or not staff:
        if staff:
            staff.failed_logins += 1
            if staff.failed_logins >= MAX_FAILED:
                staff.failed_logins = 0
                staff.locked_until = ctx.now + timedelta(minutes=LOCK_MINUTES)
                audit.record(ctx, staff.id, "staff.locked")
            await ctx.session.commit()
        raise ApiError(LOGIN_ERROR, 401)
    if not staff.active:
        raise ApiError("This account is deactivated. Contact a Super Admin.", 403)

    staff.failed_logins = 0
    staff.locked_until = None
    staff.last_login_at = ctx.now
    if needs_rehash(staff.password_hash):
        staff.password_hash = hash_password(password)
    token = new_token()
    ctx.session.add(StaffSession(token_hash=token_id(token), staff_id=staff.id, expires_at=ctx.now + timedelta(hours=SESSION_HOURS)))
    await ctx.session.execute(delete(StaffSession).where(StaffSession.staff_id == staff.id, StaffSession.expires_at < ctx.now))
    audit.record(ctx, staff.id, "staff.login")
    return staff, CookieOp(ADMIN_SESSION_COOKIE, token, SESSION_HOURS * 3600)


async def logout(ctx: Ctx) -> None:
    token = ctx.cookies.get(ADMIN_SESSION_COOKIE)
    if token:
        await ctx.session.execute(delete(StaffSession).where(StaffSession.token_hash == token_id(token)))


async def change_password(ctx: Ctx, staff: Staff, body: Json) -> None:
    current = body.get("currentPassword") if isinstance(body.get("currentPassword"), str) else ""
    new = body.get("newPassword") if isinstance(body.get("newPassword"), str) else ""
    confirm = body.get("confirmPassword") if isinstance(body.get("confirmPassword"), str) else ""
    fields: dict[str, str] = {}
    if not verify_password(current, staff.password_hash):
        fields["currentPassword"] = "Your current password isn't correct."
    if len(new) < MIN_STAFF_PASSWORD:
        fields["newPassword"] = f"Use at least {MIN_STAFF_PASSWORD} characters."
    elif len(new) > 200:
        fields["newPassword"] = "That password is too long."
    elif new == current:
        fields["newPassword"] = "Choose a password you haven't used for this account."
    if confirm != new:
        fields["confirmPassword"] = "Passwords don't match."
    if fields:
        raise invalid_fields(fields)
    staff.password_hash = hash_password(new)
    staff.must_change_password = False
    staff.password_changed_at = ctx.now
    # Sign out every other session for this account.
    token = ctx.cookies.get(ADMIN_SESSION_COOKIE)
    await ctx.session.execute(delete(StaffSession).where(StaffSession.staff_id == staff.id, StaffSession.token_hash != (token_id(token) if token else "")))
    audit.record(ctx, staff.id, "staff.password_changed")
