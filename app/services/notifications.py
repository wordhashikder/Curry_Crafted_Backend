"""Customer notifications: stored rows created when something happens on the account.

Events: order confirmed, order in production, order delivered/collected, loyalty points added, and an upcoming
meal plan renewal. Each event has a stable key so it is only ever recorded once.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from app.core.context import Ctx
from app.models import CustomerNotification, MealPlan, Order
from app.utils.dates import LONDON, MONTHS, WEEKDAYS, iso, js_weekday

ADMIN_EVENT_LABELS = {
    "order_confirmed": "Order confirmation",
    "order_production": "Order update",
    "order_completed": "Delivery update",
    "points": "Loyalty points",
    "plan_renewal": "Plan renewal",
}


def short_day(d: datetime) -> str:
    """e.g. "Fri 11 Dec" in London time (the storefront's formatShortDay)."""
    local = d.astimezone(LONDON)
    month = "Sept" if local.month == 9 else MONTHS[local.month - 1][:3]  # Intl en-GB spelling
    return f"{WEEKDAYS[js_weekday(local.date())][:3]} {local.day} {month}"


async def notify(ctx: Ctx, customer_id: int, key: str, kind: str, title: str, body: str, at: datetime, read: bool = False) -> None:
    stmt = insert(CustomerNotification).values(customer_id=customer_id, key=key, kind=kind, title=title, body=body, at=at, read_at=ctx.now if read else None)
    await ctx.session.execute(stmt.on_conflict_do_nothing(constraint="uq_customer_notifications_customer_key"))


async def order_confirmed(ctx: Ctx, order: Order) -> None:
    if not order.customer_id:
        return
    where = "Collection" if order.fulfilment == "collection" else "Delivery"
    slot = order.collection_slot_label if order.fulfilment == "collection" else order.chilled_slot_label
    body = f"Payment received. {where}{f' on {slot}' if slot else ' details are in My orders'}."
    await notify(ctx, order.customer_id, f"order-confirmed:{order.reference}", "order_confirmed", f"Order {order.reference} confirmed", body, order.created_at)


async def order_status_changed(ctx: Ctx, order: Order, at: datetime | None = None) -> None:
    """Call whenever an order's status changes (admin Orders module, later)."""
    if not order.customer_id:
        return
    at = at or ctx.now
    if order.status == "preparing":
        await notify(
            ctx, order.customer_id, f"order-production:{order.reference}", "order_production", f"Order {order.reference} is in production", "Your order is being cooked.", at
        )
    elif order.status in ("delivered", "collected"):
        done = "collected" if order.fulfilment == "collection" else "delivered"
        await notify(
            ctx,
            order.customer_id,
            f"order-completed:{order.reference}",
            "order_completed",
            f"Order {order.reference} {done}",
            "Enjoyed it? You can leave a review from My orders.",
            at,
        )


async def points_added(ctx: Ctx, customer_id: int, tx_id: int, points: int, description: str, at: datetime) -> None:
    await notify(ctx, customer_id, f"points:{tx_id}", "points", f"{points:,} loyalty points added", f"{description}.", at)


async def sync_plan_renewals(ctx: Ctx, customer_id: int) -> None:
    """Keeps one renewal reminder per active plan, dated three days before its next box (never in the future).

    The reminder follows the plan: skipping a box moves it to the new date, and pausing or cancelling removes it.
    """
    plans = (await ctx.session.scalars(select(MealPlan).where(MealPlan.customer_id == customer_id))).all()
    existing = {
        n.key: n
        for n in (await ctx.session.scalars(select(CustomerNotification).where(CustomerNotification.customer_id == customer_id, CustomerNotification.kind == "plan_renewal"))).all()
    }
    start_of_today = ctx.now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    for p in plans:
        key = f"plan:{p.id}"
        row = existing.get(key)
        if p.status != "active":
            if row:
                await ctx.session.delete(row)
            continue
        at = min(p.next_box - timedelta(days=3), start_of_today)
        title = f"Your {p.name} renews {short_day(p.next_box)}"
        if row:
            row.title, row.at = title, at
        else:
            await notify(ctx, customer_id, key, "plan_renewal", title, "Skip or pause it from Plans if you're away.", at)
    await ctx.session.flush()


def notification_dto(n: CustomerNotification) -> dict[str, Any]:
    return {"id": str(n.id), "title": n.title, "body": n.body, "at": iso(n.at), "read": n.read_at is not None}


async def list_for(ctx: Ctx, customer_id: int) -> list[dict[str, Any]]:
    await sync_plan_renewals(ctx, customer_id)
    rows = (
        await ctx.session.scalars(
            select(CustomerNotification).where(CustomerNotification.customer_id == customer_id).order_by(CustomerNotification.at.desc(), CustomerNotification.id.desc())
        )
    ).all()
    return [notification_dto(n) for n in rows]


async def mark_read(ctx: Ctx, customer_id: int, ids: list[int] | None) -> None:
    stmt = update(CustomerNotification).where(CustomerNotification.customer_id == customer_id, CustomerNotification.read_at.is_(None))
    if ids is not None:
        stmt = stmt.where(CustomerNotification.id.in_(ids))
    await ctx.session.execute(stmt.values(read_at=ctx.now))
