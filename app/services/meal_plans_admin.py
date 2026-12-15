"""Admin Meal Plans module: the subscription plans the business offers (five-day box, seven-day plan...).

These are the offerings. A customer's own plan (pause, skip, cancel) is a MealPlan row, shown in Subscriptions. A plan
with no price yet is "TBC": it can be saved, but it can't be switched on until the price is confirmed, and it can only
be linked to a bundle that is itself switched on. Nothing here is billed: there is no payment or automatic ordering behind plans yet.
"""

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import Ctx
from app.core.http import ApiError, invalid_fields
from app.models import Bundle, MealPlanOffering, Staff
from app.services import audit
from app.utils.coerce import js_trim, whole
from app.utils.dates import iso

FREQUENCIES = {"weekly": ("Weekly", 7), "fortnightly": ("Fortnightly", 14), "monthly": ("Monthly", 28)}
MAX_PENCE = 100_000


def dto(o: MealPlanOffering, bundles: dict[int, Bundle]) -> dict[str, Any]:
    label, days = FREQUENCIES.get(o.frequency, (o.frequency.title(), 7))
    b = bundles.get(o.bundle_id) if o.bundle_id else None
    return {
        "id": o.id,
        "name": o.name,
        "description": o.description,
        "frequency": o.frequency,
        "frequencyLabel": label if o.billing_confirmed else f"{label} (to confirm)",
        "intervalDays": days,
        "billingConfirmed": o.billing_confirmed,
        "bundle": {"id": b.id, "name": b.name, "active": b.active} if b else None,
        "pricePence": o.price_pence,
        "priceTbc": o.price_pence is None,
        "notes": o.notes,
        "active": o.active,
        "sortOrder": o.sort_order,
        "updatedAt": iso(o.updated_at or o.created_at),
    }


async def list_all(ctx: Ctx) -> dict[str, Any]:
    bundles = {b.id: b for b in (await ctx.session.scalars(select(Bundle).order_by(Bundle.sort_order, Bundle.id))).all()}
    rows = (await ctx.session.scalars(select(MealPlanOffering).order_by(MealPlanOffering.sort_order, MealPlanOffering.id))).all()
    return {
        "plans": [dto(o, bundles) for o in rows],
        "bundles": [{"id": b.id, "name": b.name, "range": b.range, "active": b.active} for b in bundles.values()],
        "frequencies": [{"value": k, "label": v[0]} for k, v in FREQUENCIES.items()],
    }


async def get(session: AsyncSession, plan_id: int, *, lock: bool = False) -> MealPlanOffering:
    stmt = select(MealPlanOffering).where(MealPlanOffering.id == plan_id)
    if lock:
        stmt = stmt.with_for_update()
    o = await session.scalar(stmt)
    if not o:
        raise ApiError("That meal plan no longer exists.", 404)
    return o


async def _parse(session: AsyncSession, body: dict[str, Any], existing: MealPlanOffering | None) -> dict[str, Any]:
    fields: dict[str, str] = {}
    name = js_trim(body["name"]) if isinstance(body.get("name"), str) else ""
    others = (await session.scalars(select(MealPlanOffering))).all()
    if not 2 <= len(name) <= 120:
        fields["name"] = "Enter the plan name."
    elif any(o.name.lower() == name.lower() and (not existing or o.id != existing.id) for o in others):
        fields["name"] = "Another plan already has this name."
    frequency = body.get("frequency")
    if frequency not in FREQUENCIES:
        fields["frequency"] = "Choose how often the box is sent."
    price: int | None = None
    if body.get("pricePence") not in (None, ""):
        price = whole(body.get("pricePence"))
        if price is None or not 1 <= price <= MAX_PENCE:
            fields["pricePence"] = "Enter a price from £0.01 to £1,000, or leave it empty for TBC."
    bundle_id = whole(body.get("bundleId")) if body.get("bundleId") not in (None, "") else None
    if bundle_id is not None and not await session.scalar(select(Bundle.id).where(Bundle.id == bundle_id)):
        fields["bundleId"] = "That bundle no longer exists."
    order = whole(body.get("sortOrder"))
    if order is None or not 0 <= order <= 999:
        fields["sortOrder"] = "Enter a display order from 0 to 999."
    description = js_trim(body["description"])[:600] if isinstance(body.get("description"), str) else ""
    notes = js_trim(body["notes"])[:300] if isinstance(body.get("notes"), str) else ""
    if fields:
        raise invalid_fields(fields)
    return {
        "name": name,
        "description": description,
        "frequency": frequency,
        "billing_confirmed": body.get("billingConfirmed") is True,
        "bundle_id": bundle_id,
        "price_pence": price,
        "notes": notes,
        "sort_order": order,
    }


async def _check_can_be_on(session: AsyncSession, o: MealPlanOffering) -> None:
    if o.price_pence is None:
        raise ApiError("Confirm the price before switching this plan on. Plans with a price to be confirmed stay hidden.", 409)
    if o.bundle_id:
        b = await session.get(Bundle, o.bundle_id)
        if b and not b.active:
            raise ApiError(f"The linked bundle ({b.name}) is switched off. Switch it on first, or unlink it.", 409)


async def create(ctx: Ctx, staff: Staff, body: dict[str, Any]) -> MealPlanOffering:
    values = await _parse(ctx.session, body, None)
    o = MealPlanOffering(active=False, created_at=ctx.now, **values)
    ctx.session.add(o)
    await ctx.session.flush()
    audit.record(ctx, staff.id, "meal_plans.create", str(o.id), {"name": o.name})
    return o


async def update(ctx: Ctx, staff: Staff, plan_id: int, body: dict[str, Any]) -> MealPlanOffering:
    o = await get(ctx.session, plan_id, lock=True)
    values = await _parse(ctx.session, body, o)
    diff = {k: {"from": getattr(o, k), "to": v} for k, v in values.items() if getattr(o, k) != v}
    for k, v in values.items():
        setattr(o, k, v)
    if o.active:
        await _check_can_be_on(ctx.session, o)  # an edit can't leave a live plan without a price
    o.updated_at = ctx.now
    audit.record(ctx, staff.id, "meal_plans.update", str(o.id), diff)
    return o


async def set_active(ctx: Ctx, staff: Staff, plan_id: int, active: bool) -> MealPlanOffering:
    o = await get(ctx.session, plan_id, lock=True)
    if active:
        await _check_can_be_on(ctx.session, o)
    if o.active != active:
        o.active = active
        o.updated_at = ctx.now
        audit.record(ctx, staff.id, "meal_plans.activate" if active else "meal_plans.deactivate", str(o.id), {"name": o.name})
    return o
