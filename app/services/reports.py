"""Admin Reports: sales, product ("production") and operational reporting, computed from the real order records.

A sale is a paid order that hasn't been cancelled. Days are Europe/London calendar days, taken from the payment time.
Refunds and discounts come from the orders themselves, so every figure traces back to rows that can be exported.
"""

from datetime import date, timedelta
from typing import Any

from sqlalchemy import Date, cast, func, literal_column, select

from app.core.context import Ctx
from app.models import Category, MealPlan, Order, OrderItem, Product
from app.services.csvutil import pounds, to_csv
from app.services.dashboard import STATUS_LABELS
from app.services.fulfilment import DUE_STATUSES
from app.utils.dates import LONDON

PERIODS = (7, 14, 30, 90)
SOLD = (Order.payment_status == "paid", Order.status != "cancelled")


def period_days(value: int) -> int:
    return value if value in PERIODS else 30


def _today(ctx: Ctx) -> date:
    return ctx.now.astimezone(LONDON).date()


def _local_day(col):
    # A literal (not a bound parameter) so SELECT and GROUP BY are the same expression to Postgres.
    return cast(func.timezone(literal_column("'Europe/London'"), col), Date)


def _sold_day():
    return _local_day(func.coalesce(Order.paid_at, Order.created_at))


async def sales(ctx: Ctx, days: int) -> dict[str, Any]:
    days = period_days(days)
    today = _today(ctx)
    start = today - timedelta(days=days - 1)
    in_period = (_sold_day() >= start, _sold_day() <= today)
    revenue, orders, discount, refunded = (
        await ctx.session.execute(
            select(
                func.coalesce(func.sum(Order.total_pence), 0),
                func.count(),
                func.coalesce(func.sum(Order.discount_pence + Order.reward_discount_pence), 0),
                func.coalesce(func.sum(Order.refunded_pence), 0),
            ).where(*SOLD, *in_period)
        )
    ).one()
    revenue, orders, discount, refunded = int(revenue), int(orders), int(discount), int(refunded)

    daily_start = today - timedelta(days=13)
    rows = (await ctx.session.execute(select(_sold_day(), func.sum(Order.total_pence), func.count()).where(*SOLD, _sold_day() >= daily_start, _sold_day() <= today).group_by(_sold_day()))).all()
    by_day = {d: (int(r), int(n)) for d, r, n in rows}
    daily = [{"date": (daily_start + timedelta(days=i)).isoformat(), "revenuePence": by_day.get(daily_start + timedelta(days=i), (0, 0))[0], "orders": by_day.get(daily_start + timedelta(days=i), (0, 0))[1]} for i in range(14)]

    monday = today - timedelta(days=today.weekday())
    first = monday - timedelta(weeks=7)
    week_rows = (
        await ctx.session.execute(
            select(_sold_day(), func.sum(Order.total_pence), func.count(), func.sum(Order.refunded_pence), func.sum(Order.discount_pence + Order.reward_discount_pence))
            .where(*SOLD, _sold_day() >= first, _sold_day() <= today)
            .group_by(_sold_day())
        )
    ).all()
    by_week: dict[date, tuple[int, int, int, int]] = {}
    for d, r, n, rf, dc in week_rows:
        w = d - timedelta(days=d.weekday())  # the Monday of that day's week
        cur = by_week.get(w, (0, 0, 0, 0))
        by_week[w] = (cur[0] + int(r), cur[1] + int(n), cur[2] + int(rf), cur[3] + int(dc))
    weekly = []
    for i in range(8):
        w = first + timedelta(weeks=i)
        r, n, rf, dc = by_week.get(w, (0, 0, 0, 0))
        weekly.append({"weekStart": w.isoformat(), "revenuePence": r, "orders": n, "averagePence": round(r / n) if n else 0, "refundedPence": rf, "discountPence": dc})
    return {
        "days": days,
        "from": start.isoformat(),
        "to": today.isoformat(),
        "kpis": {"revenuePence": revenue, "orders": orders, "averageOrderPence": round(revenue / orders) if orders else 0, "refundedPence": refunded, "netRevenuePence": revenue - refunded, "discountPence": discount},
        "daily": daily,
        "weekly": weekly,
        "periods": list(PERIODS),
    }


async def sales_csv(ctx: Ctx, days: int) -> tuple[str, int]:
    data = await sales(ctx, days)
    body: list[list[Any]] = [["Day", d["date"], pounds(d["revenuePence"]), d["orders"], "", "", ""] for d in data["daily"]]
    body += [["Week starting", w["weekStart"], pounds(w["revenuePence"]), w["orders"], pounds(w["averagePence"]), pounds(w["refundedPence"]), pounds(w["discountPence"])] for w in data["weekly"]]
    return to_csv(["Period", "Date", "Revenue (GBP)", "Orders", "Average order (GBP)", "Refunds (GBP)", "Discounts (GBP)"], body), len(body)


async def products(ctx: Ctx, days: int) -> dict[str, Any]:
    days = period_days(days)
    today = _today(ctx)
    start = today - timedelta(days=days - 1)
    cond = (*SOLD, Order.status != "refunded", _sold_day() >= start, _sold_day() <= today)
    base = select(OrderItem.kind, OrderItem.ref_id, OrderItem.name, func.sum(OrderItem.quantity), func.sum(OrderItem.line_total_pence)).join(Order, Order.id == OrderItem.order_id).where(*cond).group_by(OrderItem.kind, OrderItem.ref_id, OrderItem.name)
    rows = (await ctx.session.execute(base)).all()
    prods = [(k, rid, n, int(q), int(r)) for k, rid, n, q, r in rows if k == "product"]
    bundles = [(k, rid, n, int(q), int(r)) for k, rid, n, q, r in rows if k == "bundle"]
    cats = {key: name for key, name in (await ctx.session.execute(select(Category.key, Category.name))).all()}
    cat_of = {i: c for i, c in (await ctx.session.execute(select(Product.id, Product.category).where(Product.id.in_([p[1] for p in prods] or [0])))).all()}
    by_cat: dict[str, list[int]] = {}
    for _k, rid, _n, q, r in prods:
        key = cat_of.get(rid, "other")
        cur = by_cat.setdefault(key, [0, 0])
        cur[0] += q
        cur[1] += r
    top = sorted(prods, key=lambda p: (-p[3], p[2]))[:15]
    plans = (await ctx.session.execute(select(MealPlan.name, MealPlan.status, func.count(), func.coalesce(func.sum(MealPlan.price_pence), 0)).group_by(MealPlan.name, MealPlan.status))).all()
    plan_map: dict[str, dict[str, Any]] = {}
    for name, status, n, value in plans:
        e = plan_map.setdefault(name, {"name": name, "active": 0, "paused": 0, "cancelled": 0, "activeValuePence": 0})
        e[status] = int(n)
        if status == "active":
            e["activeValuePence"] = int(value)
    return {
        "days": days,
        "from": start.isoformat(),
        "to": today.isoformat(),
        "topProducts": [{"name": n, "units": q, "revenuePence": r} for _k, _i, n, q, r in top],
        "categories": sorted(({"name": cats.get(k, k.replace("-", " ").title()), "units": v[0], "revenuePence": v[1]} for k, v in by_cat.items()), key=lambda c: -c["units"]),
        "bundles": sorted(({"name": n, "units": q, "revenuePence": r} for _k, _i, n, q, r in bundles), key=lambda b: -b["units"])[:15],
        "mealPlans": sorted(plan_map.values(), key=lambda p: -(p["active"] + p["paused"] + p["cancelled"])),
        "totals": {"units": sum(p[3] for p in prods) + sum(b[3] for b in bundles), "products": len(prods), "bundlesSold": sum(b[3] for b in bundles)},
        "periods": list(PERIODS),
    }


async def products_csv(ctx: Ctx, days: int) -> tuple[str, int]:
    data = await products(ctx, days)
    body: list[list[Any]] = [["Product", r["name"], r["units"], pounds(r["revenuePence"])] for r in data["topProducts"]]
    body += [["Category", r["name"], r["units"], pounds(r["revenuePence"])] for r in data["categories"]]
    body += [["Bundle", r["name"], r["units"], pounds(r["revenuePence"])] for r in data["bundles"]]
    return to_csv(["Type", "Name", "Units sold", "Revenue (GBP)"], body), len(body)


async def operations(ctx: Ctx, days: int) -> dict[str, Any]:
    days = period_days(days)
    today = _today(ctx)
    start = today - timedelta(days=days - 1)
    cond = (*SOLD, _sold_day() >= start, _sold_day() <= today)
    split = (await ctx.session.execute(select(Order.fulfilment, func.count(), func.coalesce(func.sum(Order.total_pence), 0)).where(*cond).group_by(Order.fulfilment))).all()
    slot = func.coalesce(Order.collection_slot_label, Order.chilled_slot_label)
    slots = (await ctx.session.execute(select(slot, Order.fulfilment, func.count()).where(*cond, slot.is_not(None)).group_by(slot, Order.fulfilment).order_by(func.count().desc()))).all()
    statuses = (await ctx.session.execute(select(Order.status, func.count()).where(*cond).group_by(Order.status))).all()
    location = ctx.config.get("collection", {}).get("location", {}).get("name", "Collection point")
    collect = int(next((n for f, n, _r in split if f == "collection"), 0))
    # Kitchen workload: orders that are paid and due but not yet delivered or collected.
    open_orders = (await ctx.session.execute(select(Order.packing_status, func.count()).where(Order.payment_status == "paid", Order.status.in_(("confirmed", "preparing"))).group_by(Order.packing_status))).all()
    pack = {k: int(n) for k, n in open_orders}
    units_open = int(
        await ctx.session.scalar(select(func.coalesce(func.sum(OrderItem.quantity), 0)).join(Order, Order.id == OrderItem.order_id).where(Order.payment_status == "paid", Order.status.in_(("confirmed", "preparing")))) or 0
    )
    distinct_open = int(
        await ctx.session.scalar(select(func.count(func.distinct(OrderItem.name))).join(Order, Order.id == OrderItem.order_id).where(Order.payment_status == "paid", Order.status.in_(("confirmed", "preparing")))) or 0
    )
    delivered = int(await ctx.session.scalar(select(func.count()).select_from(Order).where(*cond, Order.status.in_(DUE_STATUSES[-2:]))) or 0)
    return {
        "days": days,
        "from": start.isoformat(),
        "to": today.isoformat(),
        "fulfilment": [{"type": f, "label": "Delivery" if f == "delivery" else "Click & Collect", "orders": int(n), "revenuePence": int(r)} for f, n, r in split],
        "slots": [{"label": s, "type": f, "orders": int(n)} for s, f, n in slots],
        "statuses": [{"status": s, "label": STATUS_LABELS.get(s, s), "orders": int(n)} for s, n in statuses],
        "collectionLocations": [{"name": location, "orders": collect}] if collect else [],
        "production": {"ordersToPack": sum(pack.values()), "awaiting": pack.get("awaiting", 0), "inProgress": pack.get("in_progress", 0), "packed": pack.get("packed", 0), "unitsOpen": units_open, "distinctProducts": distinct_open},
        "completed": delivered,
        "periods": list(PERIODS),
    }


async def operations_csv(ctx: Ctx, days: int) -> tuple[str, int]:
    data = await operations(ctx, days)
    body: list[list[Any]] = [["Fulfilment", r["label"], r["orders"], pounds(r["revenuePence"])] for r in data["fulfilment"]]
    body += [["Time slot", f"{r['label']} ({r['type']})", r["orders"], ""] for r in data["slots"]]
    body += [["Status", r["label"], r["orders"], ""] for r in data["statuses"]]
    body += [["Collection location", r["name"], r["orders"], ""] for r in data["collectionLocations"]]
    return to_csv(["Section", "Name", "Orders", "Revenue (GBP)"], body), len(body)
