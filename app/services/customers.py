"""Customer sessions and account data."""

import re
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, select

from app.core.context import Ctx
from app.core.http import CookieOp
from app.core.security import new_token, random_code, token_id
from app.models import Customer, CustomerSession

SESSION_COOKIE = "cc_session"
ORDERS_COOKIE = "cc_orders"
POSTCODE_COOKIE = "cc_postcode"
DAY = 86_400
SESSION_DAYS = 30


def customer_dto(c: Customer) -> dict[str, Any]:
    return {
        "id": c.id,
        "name": c.name,
        "email": c.email,
        "phone": c.phone,
        "referralCode": c.referral_code,
        "marketingEmail": c.marketing_email,
        "marketingSms": c.marketing_sms,
    }


async def current_customer(ctx: Ctx) -> Customer | None:
    if "customer" in ctx.cache:
        return ctx.cache["customer"]
    customer = None
    token = ctx.cookies.get(SESSION_COOKIE)
    if token:
        row = await ctx.session.get(CustomerSession, token_id(token))
        if row and row.expires_at > ctx.now:
            found = await ctx.session.get(Customer, row.customer_id)
            customer = found if found and found.active else None  # a deactivated account is signed out
    ctx.cache["customer"] = customer
    return customer


async def start_session(ctx: Ctx, customer_id: int) -> CookieOp:
    token = new_token()
    ctx.session.add(CustomerSession(token_hash=token_id(token), customer_id=customer_id, expires_at=ctx.now + timedelta(days=SESSION_DAYS)))
    # Housekeeping: drop this customer's expired sessions.
    await ctx.session.execute(delete(CustomerSession).where(CustomerSession.customer_id == customer_id, CustomerSession.expires_at < ctx.now))
    return CookieOp(SESSION_COOKIE, token, SESSION_DAYS * DAY)


async def end_session(ctx: Ctx) -> None:
    token = ctx.cookies.get(SESSION_COOKIE)
    if token:
        await ctx.session.execute(delete(CustomerSession).where(CustomerSession.token_hash == token_id(token)))


async def revoke_other_sessions(ctx: Ctx, customer_id: int) -> None:
    """After a password change, every other signed-in device is signed out."""
    token = ctx.cookies.get(SESSION_COOKIE)
    keep = token_id(token) if token else ""
    await ctx.session.execute(delete(CustomerSession).where(CustomerSession.customer_id == customer_id, CustomerSession.token_hash != keep))


def postcode_cookie(postcode: str | None) -> CookieOp:
    return CookieOp(POSTCODE_COOKIE, postcode or "", 30 * DAY if postcode else 0)


def remembered_orders(ctx: Ctx) -> list[str]:
    """Order references created in this browser, so guests can view their own confirmation page."""
    return [r for r in (ctx.cookies.get(ORDERS_COOKIE) or "").split(".") if r]


def remember_order(ctx: Ctx, reference: str) -> CookieOp:
    refs = [reference, *[r for r in remembered_orders(ctx) if r != reference]][:10]
    return CookieOp(ORDERS_COOKIE, ".".join(refs), 30 * DAY)


async def generate_referral_code(ctx: Ctx, name: str) -> str:
    stem = re.sub(r"[^A-Z]", "", name.upper())[:5] or "CURRY"
    while True:
        code = f"{stem}-{random_code(5)}"
        if not await ctx.session.scalar(select(Customer.id).where(Customer.referral_code == code)):
            return code
