"""One identity layer for every kind of account.

Customers and staff keep their own tables (their rules differ: staff have roles, lockout and a longer minimum
password), but sign-in, sign-out, "who am I", session management and password recovery all go through here, so the
API has a single login endpoint and the role is always *detected from the credentials*, never chosen by the caller.

Sessions are opaque random tokens stored hashed on the server. A browser carries one in an HttpOnly cookie; API tools
and mobile apps can carry the same token as ``Authorization: Bearer <token>``.
"""

import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal

from sqlalchemy import delete, func, select, update

from app.core.config import get_settings
from app.core.context import Ctx
from app.core.http import ApiError, CookieOp, invalid_fields
from app.core.permissions import capabilities_for
from app.core.security import hash_password, needs_rehash, new_token, token_id, verify_password
from app.models import Customer, CustomerSession, PasswordReset, Staff, StaffSession
from app.services import audit, mailer, staff_auth
from app.services import customers as customer_service
from app.services.customers import SESSION_COOKIE, SESSION_DAYS, customer_dto
from app.services.staff_auth import ADMIN_SESSION_COOKIE, LOCK_MINUTES, MAX_FAILED, MIN_STAFF_PASSWORD, SESSION_HOURS, staff_dto
from app.utils.coerce import EMAIL_RE, Json, text
from app.utils.dates import iso

log = logging.getLogger("app.identity")
Kind = Literal["customer", "staff"]

CUSTOMER_ROLE = "Customer"
MIN_CUSTOMER_PASSWORD = 8
MAX_PASSWORD = 200
RESET_MINUTES = 60
RESET_COOLDOWN_SECONDS = 60
LOGIN_ERROR = "That email and password don't match our records."

# Which kind of account each website accepts.
PORTAL_KIND: dict[str, Kind] = {"storefront": "customer", "dashboard": "staff"}
KIND_PORTAL: dict[str, str] = {"customer": "storefront", "staff": "dashboard"}


@dataclass
class Principal:
    """The signed-in account, whichever table it lives in."""

    kind: Kind
    customer: Customer | None = None
    staff: Staff | None = None

    @property
    def id(self) -> int:
        return self.staff.id if self.kind == "staff" else self.customer.id  # type: ignore[union-attr]

    @property
    def role(self) -> str:
        return self.staff.role if self.staff else CUSTOMER_ROLE

    @property
    def portal(self) -> str:
        return KIND_PORTAL[self.kind]

    @property
    def email(self) -> str:
        return self.staff.email if self.staff else self.customer.email  # type: ignore[union-attr]


def principal_dto(p: Principal) -> dict[str, Any]:
    if p.staff:
        s = p.staff
        return {
            "kind": "staff",
            "role": s.role,
            "portal": "dashboard",
            "id": s.id,
            "name": s.name,
            "email": s.email,
            "mustChangePassword": s.must_change_password,
            "lastLoginAt": iso(s.last_login_at),
            "capabilities": capabilities_for(s.role),
        }
    c = p.customer
    assert c is not None
    return {
        "kind": "customer",
        "role": CUSTOMER_ROLE,
        "portal": "storefront",
        "id": c.id,
        "name": c.name,
        "email": c.email,
        "mustChangePassword": False,
        "lastLoginAt": None,
        "capabilities": [],
    }


def legacy_keys(p: Principal | None) -> dict[str, Any]:
    """The response keys the two websites were built against (user for customers, staff for staff)."""
    if p is None:
        return {"user": None, "staff": None}
    return {"user": customer_dto(p.customer)} if p.customer else {"staff": staff_dto(p.staff)}  # type: ignore[arg-type]


async def current_principal(ctx: Ctx) -> Principal | None:
    staff = await staff_auth.current_staff(ctx)
    if staff:
        return Principal("staff", staff=staff)
    customer = await customer_service.current_customer(ctx)
    return Principal("customer", customer=customer) if customer else None


def _str(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _audience(body: Json) -> str | None:
    value = body.get("audience")
    if value is None or value == "":
        return None
    if value not in PORTAL_KIND:
        raise ApiError("Invalid request.", 400)
    return value


@dataclass
class LoginResult:
    principal: Principal
    cookie: CookieOp  # the session; `.value` is the token


# --------------------------------------------------------------------------- sign in


async def login(ctx: Ctx, body: Json) -> LoginResult:
    """Check the credentials against every kind of account and sign the matching one in.

    The caller never says which role it is. ``audience`` ("storefront" | "dashboard") only says which website is
    asking: it breaks a tie if the same email and password exist as both a customer and a staff account, and it
    stops an account from signing in on the wrong website (``wrong_portal``), without creating a session.
    """
    email = text(body.get("email"), 200).lower()
    password = _str(body.get("password"))
    audience = _audience(body)
    fields: dict[str, str] = {}
    if not EMAIL_RE.match(email):
        fields["email"] = "Enter your email address."
    if not password:
        fields["password"] = "Enter your password."
    if fields:
        raise invalid_fields(fields)

    staff = await ctx.session.scalar(select(Staff).where(func.lower(Staff.email) == email).with_for_update())
    customer = await ctx.session.scalar(select(Customer).where(Customer.email == email))
    locked = bool(staff and staff.locked_until and staff.locked_until > ctx.now)

    staff_ok = bool(staff) and not locked and verify_password(password, staff.password_hash)  # type: ignore[union-attr]
    customer_ok = bool(customer) and verify_password(password, customer.password_hash)  # type: ignore[union-attr]
    if not staff and not customer:
        verify_password(password, None)  # same work for unknown emails, so timing doesn't reveal them

    if staff_ok and customer_ok:
        kind: Kind = "customer" if audience == "storefront" else "staff"
    elif staff_ok:
        kind = "staff"
    elif customer_ok:
        kind = "customer"
    else:
        if staff and not locked:
            staff.failed_logins += 1
            if staff.failed_logins >= MAX_FAILED:
                staff.failed_logins = 0
                staff.locked_until = ctx.now + timedelta(minutes=LOCK_MINUTES)
                audit.record(ctx, staff.id, "staff.locked")
            await ctx.session.commit()
        if locked:
            raise ApiError("Too many failed attempts. Try again in a few minutes.", 429)
        raise ApiError(LOGIN_ERROR, 401)

    if audience and PORTAL_KIND[audience] != kind:
        if kind == "staff":
            raise ApiError(
                "That's a staff account. Please sign in through the Curry Crafted staff dashboard.", 403, {"code": "wrong_portal", "portal": "dashboard", "role": staff.role}
            )  # type: ignore[union-attr]
        raise ApiError("That's a customer account. Please sign in on the Curry Crafted website.", 403, {"code": "wrong_portal", "portal": "storefront", "role": CUSTOMER_ROLE})

    if kind == "customer" and customer is not None and not customer.active:
        raise ApiError("This account has been deactivated. Please contact Curry Crafted if you think this is a mistake.", 403, {"code": "account_deactivated"})
    if kind == "staff":
        assert staff is not None
        cookie = await staff_auth.open_session(ctx, staff, password)
        return LoginResult(Principal("staff", staff=staff), cookie)
    assert customer is not None
    if needs_rehash(customer.password_hash):
        customer.password_hash = hash_password(password)
    return LoginResult(Principal("customer", customer=customer), await customer_service.start_session(ctx, customer.id))


# --------------------------------------------------------------------------- sessions


def _session_model(p: Principal):
    return (StaffSession, StaffSession.staff_id) if p.kind == "staff" else (CustomerSession, CustomerSession.customer_id)


def cookie_name(p: Principal) -> str:
    return ADMIN_SESSION_COOKIE if p.kind == "staff" else SESSION_COOKIE


async def logout(ctx: Ctx) -> list[CookieOp]:
    """End whichever session this request carries and clear its cookie."""
    cleared: list[CookieOp] = []
    for name, model in ((SESSION_COOKIE, CustomerSession), (ADMIN_SESSION_COOKIE, StaffSession)):
        token = ctx.cookies.get(name)
        if token:
            await ctx.session.execute(delete(model).where(model.token_hash == token_id(token)))
            cleared.append(CookieOp(name, "", 0))
    return cleared


async def refresh(ctx: Ctx, p: Principal) -> CookieOp:
    """Swap the current session token for a new one with a full lifetime. The old token stops working."""
    model, _owner = _session_model(p)
    old = ctx.cookies.get(cookie_name(p))
    if old:
        await ctx.session.execute(delete(model).where(model.token_hash == token_id(old)))
    token = new_token()
    ttl = timedelta(hours=SESSION_HOURS) if p.kind == "staff" else timedelta(days=SESSION_DAYS)
    values: dict[str, Any] = {"token_hash": token_id(token), "expires_at": ctx.now + ttl}
    ctx.session.add(model(**values, **({"staff_id": p.id} if p.kind == "staff" else {"customer_id": p.id})))
    seconds = int(ttl.total_seconds())
    return CookieOp(cookie_name(p), token, seconds)


async def list_sessions(ctx: Ctx, p: Principal) -> list[dict[str, Any]]:
    model, owner = _session_model(p)
    rows = (await ctx.session.scalars(select(model).where(owner == p.id, model.expires_at > ctx.now).order_by(model.created_at.desc()))).all()
    current = token_id(ctx.cookies[cookie_name(p)]) if ctx.cookies.get(cookie_name(p)) else ""
    return [{"id": r.token_hash[:16], "createdAt": iso(r.created_at), "expiresAt": iso(r.expires_at), "current": r.token_hash == current} for r in rows]


async def revoke_session(ctx: Ctx, p: Principal, session_id: str) -> bool:
    model, owner = _session_model(p)
    if len(session_id) < 8:
        return False
    rows = (await ctx.session.scalars(select(model).where(owner == p.id, model.token_hash.startswith(session_id)))).all()
    if len(rows) != 1:
        return False
    await ctx.session.delete(rows[0])
    return True


async def revoke_all_sessions(ctx: Ctx, p: Principal) -> None:
    model, owner = _session_model(p)
    await ctx.session.execute(delete(model).where(owner == p.id))


# --------------------------------------------------------------------------- change password


async def change_customer_password(ctx: Ctx, customer: Customer, body: Json) -> None:
    current = _str(body.get("currentPassword"))
    new = _str(body.get("newPassword"))
    fields: dict[str, str] = {}
    if not verify_password(current, customer.password_hash):
        fields["currentPassword"] = "Your current password isn't correct."
    if len(new) < MIN_CUSTOMER_PASSWORD or len(new) > MAX_PASSWORD:
        fields["newPassword"] = f"Use at least {MIN_CUSTOMER_PASSWORD} characters."
    if isinstance(body.get("confirmPassword"), str) and body["confirmPassword"] != new:
        fields["confirmPassword"] = "Passwords don't match."
    if fields:
        raise invalid_fields(fields)
    customer.password_hash = hash_password(new)
    await customer_service.revoke_other_sessions(ctx, customer.id)


async def change_password(ctx: Ctx, p: Principal, body: Json) -> None:
    if p.staff:
        await staff_auth.change_password(ctx, p.staff, body)
    else:
        await change_customer_password(ctx, p.customer, body)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- forgot / reset password


def _reset_link(kind: Kind, token: str) -> str | None:
    s = get_settings()
    if kind == "staff":
        base = s.dashboard_url or (None if s.is_production else "http://localhost:3001")
        return f"{base}/reset-password?token={token}" if base else None
    base = s.public_site_url or (None if s.is_production else "http://localhost:3000")
    return f"{base}/reset-password?token={token}" if base else None


def _reset_email(name: str, link: str, staff: bool) -> tuple[str, str, str]:
    who = "the Curry Crafted staff dashboard" if staff else "Curry Crafted"
    first = (name.split() or ["there"])[0]
    subject = "Reset your Curry Crafted password"
    plain = (
        f"Hello {first},\n\nWe received a request to reset the password for your account on {who}.\n\n"
        f"Choose a new password here (the link works once and expires in {RESET_MINUTES} minutes):\n{link}\n\n"
        "If you didn't ask for this, you can ignore this email: your password stays the same.\n\nCurry Crafted"
    )
    html = f"""<div style="font-family:Arial,Helvetica,sans-serif;background:#f6f1e7;padding:32px 16px;color:#1f2a24">
<table role="presentation" width="100%" style="max-width:520px;margin:0 auto;background:#ffffff;border-radius:16px;padding:32px">
<tr><td>
<p style="margin:0 0 4px;font-size:12px;letter-spacing:.14em;text-transform:uppercase;color:#a07a2c">Curry Crafted</p>
<h1 style="margin:0 0 16px;font-size:24px;color:#0f2418">Reset your password</h1>
<p style="margin:0 0 16px;line-height:1.6">Hello {first},</p>
<p style="margin:0 0 24px;line-height:1.6">We received a request to reset the password for your account on {who}. The link below works once and expires in {RESET_MINUTES} minutes.</p>
<p style="margin:0 0 24px"><a href="{link}" style="display:inline-block;background:#0f2418;color:#ffffff;text-decoration:none;padding:14px 26px;border-radius:999px;font-weight:bold">Choose a new password</a></p>
<p style="margin:0 0 8px;font-size:13px;line-height:1.6;color:#5b6660">Button not working? Paste this address into your browser:<br><span style="word-break:break-all">{link}</span></p>
<p style="margin:16px 0 0;font-size:13px;line-height:1.6;color:#5b6660">If you didn't ask for this, you can ignore this email: your password stays the same.</p>
</td></tr></table></div>"""
    return subject, plain, html


async def request_password_reset(ctx: Ctx, body: Json) -> list[tuple[str, str, str, str]]:
    """Create reset links for every account that uses this email.

    Returns the emails to send as (to, subject, text, html). The caller always answers with the same generic message,
    so the response never reveals whether an address has an account.
    """
    email = text(body.get("email"), 200).lower()
    if not EMAIL_RE.match(email):
        raise invalid_fields({"email": "Enter the email address you registered with."})
    audience = _audience(body)
    outgoing: list[tuple[str, str, str, str]] = []
    candidates: list[tuple[Kind, Staff | Customer]] = []
    staff = await ctx.session.scalar(select(Staff).where(func.lower(Staff.email) == email))
    if staff and staff.active and audience != "storefront":
        candidates.append(("staff", staff))
    customer = await ctx.session.scalar(select(Customer).where(Customer.email == email))
    if customer and audience != "dashboard":
        candidates.append(("customer", customer))

    for kind, account in candidates:
        recent = await ctx.session.scalar(
            select(PasswordReset.id).where(
                PasswordReset.kind == kind, PasswordReset.principal_id == account.id, PasswordReset.created_at > ctx.now - timedelta(seconds=RESET_COOLDOWN_SECONDS)
            )
        )
        if recent:
            continue
        token = new_token()
        link = _reset_link(kind, token)
        if link is None:  # the site address isn't configured: there is nothing safe to link to
            log.error("password reset requested but %s is not set; no email was sent", "DASHBOARD_URL" if kind == "staff" else "PUBLIC_SITE_URL")
            continue
        ctx.session.add(PasswordReset(token_hash=token_id(token), kind=kind, principal_id=account.id, expires_at=ctx.now + timedelta(minutes=RESET_MINUTES)))
        subject, plain, html = _reset_email(account.name, link, kind == "staff")
        outgoing.append((account.email, subject, plain, html))
        if kind == "staff":
            audit.record(ctx, account.id, "staff.password_reset_requested")
    return outgoing


async def send_all(messages: list[tuple[str, str, str, str]]) -> None:
    for to, subject, plain, html in messages:
        await mailer.send_email(to, subject, plain, html)


async def reset_password(ctx: Ctx, body: Json) -> None:
    token = _str(body.get("token")).strip()
    new = _str(body.get("password"))
    confirm = _str(body.get("confirmPassword"))
    invalid = ApiError("This reset link is invalid or has expired. Please request a new one.", 400, {"code": "invalid_token"})
    if not (16 <= len(token) <= 200):
        raise invalid

    row = await ctx.session.scalar(select(PasswordReset).where(PasswordReset.token_hash == token_id(token)).with_for_update())
    if not row or row.used_at is not None or row.expires_at <= ctx.now:
        raise invalid

    kind: Kind = "staff" if row.kind == "staff" else "customer"
    minimum = MIN_STAFF_PASSWORD if kind == "staff" else MIN_CUSTOMER_PASSWORD
    fields: dict[str, str] = {}
    if len(new) < minimum:
        fields["password"] = f"Use at least {minimum} characters."
    elif len(new) > MAX_PASSWORD:
        fields["password"] = "That password is too long."
    if confirm != new:
        fields["confirmPassword"] = "Passwords don't match."
    if fields:
        raise invalid_fields(fields)  # the link stays valid so they can try again

    account: Staff | Customer | None = await ctx.session.get(Staff if kind == "staff" else Customer, row.principal_id)
    if not account or (kind == "staff" and not account.active):  # type: ignore[union-attr]
        raise invalid
    if verify_password(new, account.password_hash):
        raise invalid_fields({"password": "Choose a password you haven't used for this account."})

    account.password_hash = hash_password(new)
    if isinstance(account, Staff):
        account.must_change_password = False
        account.password_changed_at = ctx.now
        account.failed_logins = 0
        account.locked_until = None
        audit.record(ctx, account.id, "staff.password_reset")
    # The link is single-use, and so is every other link requested for this account.
    await ctx.session.execute(
        update(PasswordReset).where(PasswordReset.kind == row.kind, PasswordReset.principal_id == row.principal_id, PasswordReset.used_at.is_(None)).values(used_at=ctx.now)
    )
    # Anyone who had the old password is signed out everywhere.
    await revoke_all_sessions(ctx, Principal(kind, staff=account if isinstance(account, Staff) else None, customer=account if isinstance(account, Customer) else None))
