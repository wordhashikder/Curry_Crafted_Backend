"""Customer registration. Sign-in, sign-out and the rest of authentication live in identity.py (one login for every role)."""

from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.deps import get_ctx, json_body
from app.core.context import Ctx
from app.core.http import invalid_fields, respond
from app.core.security import hash_password
from app.models import Customer, Referral
from app.services.customers import customer_dto, generate_referral_code, start_session
from app.utils.coerce import EMAIL_RE, PHONE_RE, text

router = APIRouter(prefix="/auth")


def _str(value: Any) -> str:
    return value if isinstance(value, str) else ""


@router.post("/register", summary="Create a customer account")
async def register(request: Request, ctx: Ctx = Depends(get_ctx), body: dict[str, Any] = Depends(json_body)):
    name = text(body.get("name"), 120)
    email = text(body.get("email"), 200).lower()
    phone = text(body.get("phone"), 30)
    password = _str(body.get("password"))
    confirm = _str(body.get("confirmPassword"))
    referral_code = text(body.get("referralCode"), 20).upper()

    fields: dict[str, str] = {}
    if len(name) < 2:
        fields["name"] = "Enter your full name."
    if not EMAIL_RE.match(email):
        fields["email"] = "Enter a valid email address."
    if not PHONE_RE.match(phone):
        fields["phone"] = "Enter a valid telephone number."
    if len(password) < 8:
        fields["password"] = "Use at least 8 characters."
    elif len(password) > 200:
        fields["password"] = "That password is too long."
    if confirm != password:
        fields["confirmPassword"] = "Passwords don't match."
    referrer = await ctx.session.scalar(select(Customer).where(Customer.referral_code == referral_code)) if referral_code else None
    if referral_code and not referrer:
        fields["referralCode"] = "We don't recognise that referral code."
    if fields:
        raise invalid_fields(fields)
    if await ctx.session.scalar(select(Customer.id).where(Customer.email == email)):
        raise invalid_fields({"email": "An account already exists for this email. Try signing in."})

    customer = Customer(
        name=name,
        email=email,
        phone=phone,
        password_hash=hash_password(password),
        referral_code=await generate_referral_code(ctx, name),
        referred_by_id=referrer.id if referrer else None,
        marketing_email=body.get("marketingEmail") is True,
        marketing_sms=False,
    )
    ctx.session.add(customer)
    try:
        await ctx.session.flush()
    except IntegrityError:  # the same email registered a moment ago in another request
        await ctx.session.rollback()
        raise invalid_fields({"email": "An account already exists for this email. Try signing in."}) from None
    if referrer:
        # Only recorded here; rewards are issued later, once a qualifying order is paid.
        ctx.session.add(Referral(referrer_id=referrer.id, referred_id=customer.id, status="registered", reward_points=0, created_at=ctx.now))
    cookie = await start_session(ctx, customer.id)
    await ctx.session.commit()
    return respond(request, {"user": customer_dto(customer)}, cookies=[cookie])
