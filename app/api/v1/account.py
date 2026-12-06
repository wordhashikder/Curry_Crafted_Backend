"""Signed-in customer endpoints: profile, addresses, orders, rewards, plans, reviews, notifications, group orders."""

from typing import Any

from fastapi import APIRouter, Depends, Path, Request
from sqlalchemy import select

from app.api.deps import get_ctx, json_body, require_customer
from app.core.context import Ctx
from app.core.http import ApiError, invalid_fields, respond
from app.core.security import hash_password, verify_password
from app.models import Address, Customer
from app.services import account_features, notifications
from app.services.catalog import check_postcode, parse_postcode
from app.services.customers import customer_dto, revoke_other_sessions
from app.services.orders import orders_for_customer, reward_summary
from app.utils.coerce import EMAIL_RE, PHONE_RE, text, whole

router = APIRouter(prefix="/account")


async def address_list(ctx: Ctx, customer_id: int) -> list[dict[str, Any]]:
    rows = (await ctx.session.scalars(select(Address).where(Address.customer_id == customer_id).order_by(Address.id))).all()
    out = []
    for a in rows:
        # Delivery eligibility for the saved postcode, from the same check the postcode checker uses.
        checked = await check_postcode(ctx, a.postcode)
        out.append(
            {
                "id": a.id,
                "label": a.label,
                "line1": a.line1,
                "line2": a.line2,
                "city": a.city,
                "postcode": a.postcode,
                "isDefault": a.is_default,
                "chilled": checked["valid"] and checked["result"]["chilled"],
            }
        )
    return out


@router.get("/addresses")
async def get_addresses(request: Request, ctx: Ctx = Depends(get_ctx), customer: Customer = Depends(require_customer)):
    return respond(request, {"addresses": await address_list(ctx, customer.id)})


@router.post("/addresses")
async def change_addresses(request: Request, ctx: Ctx = Depends(get_ctx), customer: Customer = Depends(require_customer), body: dict[str, Any] = Depends(json_body)):
    action = text(body.get("action"), 20) or "create"
    address_id = whole(body.get("id"))
    mine = list((await ctx.session.scalars(select(Address).where(Address.customer_id == customer.id).order_by(Address.id).with_for_update())).all())

    # Every operation is scoped to the signed-in customer, so one account can never touch another's addresses.
    if action == "delete":
        for a in mine:
            if a.id == address_id:
                await ctx.session.delete(a)
        await ctx.session.commit()
        return respond(request, {"addresses": await address_list(ctx, customer.id)})
    if action == "default":
        for a in mine:
            a.is_default = a.id == address_id
        await ctx.session.commit()
        return respond(request, {"addresses": await address_list(ctx, customer.id)})

    line1 = text(body.get("line1"), 160)
    city = text(body.get("city"), 80)
    pc = parse_postcode(text(body.get("postcode"), 12))
    fields: dict[str, str] = {}
    if len(line1) < 3:
        fields["line1"] = "Enter the first line of the address."
    if len(city) < 2:
        fields["city"] = "Enter a town or city."
    if not pc:
        fields["postcode"] = "Enter a full UK postcode."
    if fields or not pc:
        raise invalid_fields(fields)
    if action == "update":
        # Edit uses the same validation as adding an address; line 2 is kept unless a new one is sent.
        existing = next((a for a in mine if a.id == address_id), None)
        if not existing:
            raise ApiError("That address could not be found.", 404)
        existing.label = text(body.get("label"), 40) or existing.label
        existing.line1 = line1
        if isinstance(body.get("line2"), str):
            existing.line2 = text(body.get("line2"), 160)
        existing.city = city
        existing.postcode = pc["formatted"]
        await ctx.session.commit()
        return respond(request, {"addresses": await address_list(ctx, customer.id)})
    if len(mine) >= 10:
        raise ApiError("You can save up to 10 addresses.", 422)
    make_default = body.get("isDefault") is True or not mine
    if make_default:
        for a in mine:
            a.is_default = False
    ctx.session.add(
        Address(
            customer_id=customer.id,
            label=text(body.get("label"), 40) or "Home",
            line1=line1,
            line2=text(body.get("line2"), 160),
            city=city,
            postcode=pc["formatted"],
            is_default=make_default,
        )
    )
    await ctx.session.commit()
    return respond(request, {"addresses": await address_list(ctx, customer.id)})


@router.post("/details")
async def details(request: Request, ctx: Ctx = Depends(get_ctx), customer: Customer = Depends(require_customer), body: dict[str, Any] = Depends(json_body)):
    name = text(body.get("name"), 120)
    email = text(body.get("email"), 200).lower()
    phone = text(body.get("phone"), 30)
    fields: dict[str, str] = {}
    if len(name) < 2:
        fields["name"] = "Enter your full name."
    if not EMAIL_RE.match(email):
        fields["email"] = "Enter a valid email address."
    if not PHONE_RE.match(phone):
        fields["phone"] = "Enter a valid telephone number."
    if fields:
        raise invalid_fields(fields)
    if await ctx.session.scalar(select(Customer.id).where(Customer.email == email, Customer.id != customer.id)):
        raise invalid_fields({"email": "That email is already used by another account."})
    customer.name, customer.email, customer.phone = name, email, phone
    await ctx.session.commit()
    return respond(request, {"user": customer_dto(customer)})


@router.post("/password")
async def password(request: Request, ctx: Ctx = Depends(get_ctx), customer: Customer = Depends(require_customer), body: dict[str, Any] = Depends(json_body)):
    current = body.get("currentPassword") if isinstance(body.get("currentPassword"), str) else ""
    new = body.get("newPassword") if isinstance(body.get("newPassword"), str) else ""
    fields: dict[str, str] = {}
    if not verify_password(current, customer.password_hash):
        fields["currentPassword"] = "Your current password isn't correct."
    if len(new) < 8 or len(new) > 200:
        fields["newPassword"] = "Use at least 8 characters."
    if fields:
        raise invalid_fields(fields)
    customer.password_hash = hash_password(new)
    await revoke_other_sessions(ctx, customer.id)
    await ctx.session.commit()
    return respond(request, {"updated": True})


@router.post("/preferences")
async def preferences(request: Request, ctx: Ctx = Depends(get_ctx), customer: Customer = Depends(require_customer), body: dict[str, Any] = Depends(json_body)):
    customer.marketing_email = body.get("marketingEmail") is True
    customer.marketing_sms = body.get("marketingSms") is True
    await ctx.session.commit()
    return respond(request, {"user": customer_dto(customer)})


@router.get("/orders")
async def orders(request: Request, ctx: Ctx = Depends(get_ctx), customer: Customer = Depends(require_customer)):
    return respond(request, {"orders": await orders_for_customer(ctx, customer.id)})


@router.get("/rewards")
async def rewards(request: Request, ctx: Ctx = Depends(get_ctx), customer: Customer = Depends(require_customer)):
    return respond(request, await reward_summary(ctx, customer.id))


# ----------------------------------------------------------- account features


@router.get("/plans")
async def plans(request: Request, ctx: Ctx = Depends(get_ctx), customer: Customer = Depends(require_customer)):
    return respond(request, {"plans": await account_features.list_plans(ctx, customer.id)})


@router.post("/plans/{plan_id}")
async def change_plan(
    request: Request, plan_id: int = Path(ge=1), ctx: Ctx = Depends(get_ctx), customer: Customer = Depends(require_customer), body: dict[str, Any] = Depends(json_body)
):
    plan = await account_features.change_plan(ctx, customer.id, plan_id, text(body.get("action"), 20))
    await ctx.session.commit()
    return respond(request, {"plan": plan})


@router.get("/reviews")
async def reviews(request: Request, ctx: Ctx = Depends(get_ctx), customer: Customer = Depends(require_customer)):
    return respond(request, {"reviews": await account_features.reviews_by_reference(ctx, customer.id)})


@router.post("/reviews/{reference}")
async def add_review(
    request: Request,
    reference: str = Path(pattern=r"^[A-Za-z0-9-]+$"),
    ctx: Ctx = Depends(get_ctx),
    customer: Customer = Depends(require_customer),
    body: dict[str, Any] = Depends(json_body),
):
    review = await account_features.add_review(ctx, customer, reference, body)
    await ctx.session.commit()
    return respond(request, {"review": review})


@router.get("/notifications")
async def list_notifications(request: Request, ctx: Ctx = Depends(get_ctx), customer: Customer = Depends(require_customer)):
    items = await notifications.list_for(ctx, customer.id)
    await ctx.session.commit()  # renewal reminders may have been recorded
    return respond(request, {"notifications": items, "unread": sum(1 for n in items if not n["read"])})


@router.post("/notifications/read")
async def read_notifications(request: Request, ctx: Ctx = Depends(get_ctx), customer: Customer = Depends(require_customer), body: dict[str, Any] = Depends(json_body)):
    raw = body.get("ids")
    ids = None if raw is None else [i for i in (whole(x) for x in raw if not isinstance(x, bool)) if i is not None] if isinstance(raw, list) else []
    await notifications.mark_read(ctx, customer.id, ids)
    await ctx.session.commit()
    items = await notifications.list_for(ctx, customer.id)
    return respond(request, {"notifications": items, "unread": sum(1 for n in items if not n["read"])})


@router.get("/order-updates")
async def get_order_updates(request: Request, customer: Customer = Depends(require_customer)):
    return respond(request, {"orderUpdates": customer.order_updates})


@router.post("/order-updates")
async def set_order_updates(request: Request, ctx: Ctx = Depends(get_ctx), customer: Customer = Depends(require_customer), body: dict[str, Any] = Depends(json_body)):
    customer.order_updates = body.get("orderUpdates") is True
    await ctx.session.commit()
    return respond(request, {"orderUpdates": customer.order_updates})


@router.get("/group-orders")
async def group_orders(request: Request, ctx: Ctx = Depends(get_ctx), customer: Customer = Depends(require_customer)):
    return respond(request, await account_features.group_orders(ctx, customer.id))
