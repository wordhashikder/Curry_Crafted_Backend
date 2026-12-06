"""Meal plans, order reviews and group orders for signed-in customers."""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select

from app.core.context import Ctx
from app.core.http import ApiError, invalid_fields
from app.models import Customer, GroupOrder, GroupOrderLine, GroupOrderMember, MealPlan, Order, OrderReview
from app.services.catalog import get_products
from app.utils.coerce import Json, text, whole
from app.utils.dates import iso

# ------------------------------------------------------------------- plans


def next_friday(after: datetime, weeks_ahead: int = 0) -> datetime:
    """The next Friday strictly after `after` (boxes go out on Fridays), at midday UTC."""
    d = after.astimezone(UTC).replace(hour=12, minute=0, second=0, microsecond=0)
    js_day = (d.weekday() + 1) % 7
    add = ((5 - js_day + 7) % 7) or 7
    return d + timedelta(days=add + weeks_ahead * 7)


def plan_dto(p: MealPlan) -> dict[str, Any]:
    return {
        "id": str(p.id),
        "name": p.name,
        "image": p.image,
        "frequencyLabel": p.frequency_label,
        "intervalDays": p.interval_days,
        "meals": p.meals,
        "pricePence": p.price_pence,
        "status": p.status,
        "since": iso(p.since),
        "nextBox": iso(p.next_box),
    }


async def list_plans(ctx: Ctx, customer_id: int) -> list[dict[str, Any]]:
    rows = (await ctx.session.scalars(select(MealPlan).where(MealPlan.customer_id == customer_id).order_by(MealPlan.id))).all()
    return [plan_dto(p) for p in rows]


async def change_plan(ctx: Ctx, customer_id: int, plan_id: int, action: str) -> dict[str, Any]:
    plan = await ctx.session.scalar(select(MealPlan).where(MealPlan.id == plan_id, MealPlan.customer_id == customer_id).with_for_update())
    if not plan:
        raise ApiError("That plan could not be found.", 404)
    if plan.status == "cancelled":
        raise ApiError("This plan has been cancelled.", 409)
    if action == "pause":
        plan.status = "paused"
    elif action == "cancel":
        plan.status = "cancelled"
    elif action == "skip":
        if plan.status != "active":
            raise ApiError("Only an active plan can skip a box.", 409)
        plan.next_box = plan.next_box + timedelta(days=plan.interval_days)
    elif action == "resume":
        # A box date that passed while paused rolls forward to the next Friday.
        if plan.next_box <= ctx.now:
            plan.next_box = next_friday(ctx.now)
        plan.status = "active"
    else:
        raise ApiError("Unknown action.", 400)
    plan.updated_at = ctx.now
    await ctx.session.flush()
    return plan_dto(plan)


# ----------------------------------------------------------------- reviews


def review_dto(r: OrderReview) -> dict[str, Any]:
    return {"rating": r.rating, "headline": r.headline, "reflections": r.reflections, "createdAt": iso(r.created_at)}


async def reviews_by_reference(ctx: Ctx, customer_id: int) -> dict[str, dict[str, Any]]:
    rows = (await ctx.session.execute(select(OrderReview, Order.reference).join(Order, Order.id == OrderReview.order_id).where(OrderReview.customer_id == customer_id))).all()
    return {ref: review_dto(r) for r, ref in rows}


async def add_review(ctx: Ctx, customer: Customer, reference: str, body: Json) -> dict[str, Any]:
    order = await ctx.session.scalar(select(Order).where(Order.reference == reference.upper(), Order.customer_id == customer.id, Order.payment_status == "paid"))
    if not order:
        raise ApiError("We couldn't find that order.", 404)
    rating = whole(body.get("rating"))
    headline = text(body.get("headline"), 120)
    reflections = text(body.get("reflections"), 2000)
    fields: dict[str, str] = {}
    if rating is None or not 1 <= rating <= 5:
        fields["rating"] = "Choose an overall rating."
    if fields:
        raise invalid_fields(fields)
    if await ctx.session.scalar(select(OrderReview.id).where(OrderReview.order_id == order.id)):
        raise ApiError("You've already reviewed this order.", 409)
    review = OrderReview(order_id=order.id, customer_id=customer.id, rating=rating, headline=headline, reflections=reflections, status="pending", created_at=ctx.now)
    ctx.session.add(review)
    await ctx.session.flush()
    return review_dto(review)


# ------------------------------------------------------------ group orders


async def group_orders(ctx: Ctx, customer_id: int) -> dict[str, Any]:
    """The customer's open group (if any) and saved groups, priced from today's menu."""
    groups = (await ctx.session.scalars(select(GroupOrder).where(GroupOrder.owner_id == customer_id).order_by(GroupOrder.id))).all()
    ids = [g.id for g in groups]
    lines = (await ctx.session.scalars(select(GroupOrderLine).where(GroupOrderLine.group_id.in_(ids)).order_by(GroupOrderLine.id))).all() if ids else []
    members = (await ctx.session.scalars(select(GroupOrderMember).where(GroupOrderMember.group_id.in_(ids)).order_by(GroupOrderMember.id))).all() if ids else []
    by_slug = {p["slug"]: p for p in await get_products(ctx)}

    saved = []
    for g in groups:
        dishes = []
        for ln in (x for x in lines if x.group_id == g.id):
            p = by_slug.get(ln.product_slug)
            if not p:
                continue
            v = p["variants"][0]
            dishes.append(
                {
                    "productId": p["id"],
                    "variantId": v["id"],
                    "name": p["name"],
                    "range": p["range"],
                    "qty": ln.qty,
                    "pricePence": v["pricePence"],
                    "available": p["available"],
                    "maxPerOrder": p["maxPerOrder"],
                }
            )
        if dishes:
            saved.append(
                {
                    "id": str(g.id),
                    "name": g.name,
                    "members": g.member_count,
                    "items": sum(d["qty"] for d in dishes),
                    "totalPence": sum(d["qty"] * d["pricePence"] for d in dishes),
                    "dishes": dishes,
                }
            )

    open_group = next((g for g in groups if g.status == "open"), None)
    open_dto = None
    if open_group:
        open_dto = {
            "name": open_group.name,
            "code": open_group.code,
            "openedAt": iso(open_group.opened_at),
            "members": [{"name": m.name, "items": m.items} for m in members if m.group_id == open_group.id],
        }
    return {"open": open_dto, "saved": saved}
