"""Orders & Fulfilment, the kitchen and delivery side: Production, Packing Lists, Delivery operations, postcode coverage.

All of these answer one question for a chosen day: which paid, uncancelled orders are due, and what is in them?
"Due" means the order's collection date, chilled delivery date or frozen dispatch date is that day. A delivery order that
mixes chilled and frozen food appears on both days, with only that day's food on each. Everything is read from real orders.
"""

import re
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, or_, select

from app.core.context import Ctx
from app.core.http import ApiError, invalid_fields
from app.models import ChilledPostcode, Order, OrderItem, Product, ProductionRun, Staff
from app.services import audit, categories_admin, orders_admin
from app.services.csvutil import to_csv
from app.utils.coerce import js_trim
from app.utils.dates import LONDON, iso, js_weekday

DUE_STATUSES = ("confirmed", "preparing", "dispatched", "ready", "delivered", "collected")
RUN_STATUSES = {"planned": "Planned", "in_progress": "In Progress", "completed": "Completed", "on_hold": "On Hold"}
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PREFIX_RE = re.compile(r"^[A-Z]{1,2}[0-9]{0,2}[A-Z]?$")


def parse_day(raw: str | None) -> str | None:
    if not raw:
        return None
    if not DAY_RE.match(raw):
        raise ApiError("Choose a valid date.", 422)
    try:
        date.fromisoformat(raw)
    except ValueError:
        raise ApiError("Choose a valid date.", 422) from None
    return raw


def default_day(ctx: Ctx) -> str:
    """Today if it is a delivery or collection day, otherwise the next one."""
    today = ctx.now.astimezone(LONDON).date()
    weekdays = set(ctx.config["chilledSchedule"]["deliveryWeekdays"]) | set(ctx.config["collection"]["collectionWeekdays"])
    for i in range(14):
        d = today + timedelta(days=i)
        if js_weekday(d) in weekdays:
            return d.isoformat()
    return today.isoformat()


def day_label(day: str) -> str:
    d = date.fromisoformat(day)
    return f"{d.strftime('%A')} {d.day} {d.strftime('%B %Y')}"


async def due(ctx: Ctx, day: str) -> list[tuple[Order, list[OrderItem], str]]:
    """(order, the items made or packed for that order on `day`, leg) with leg = delivery | frozen | collection."""
    orders = (
        await ctx.session.scalars(
            select(Order)
            .where(Order.payment_status == "paid", Order.status.in_(DUE_STATUSES), or_(Order.collection_date == day, Order.chilled_date == day, Order.frozen_dispatch_date == day))
            .order_by(Order.chilled_slot_id, Order.collection_slot_id, Order.id)
        )
    ).all()
    if not orders:
        return []
    items: dict[int, list[OrderItem]] = defaultdict(list)
    for it in (await ctx.session.scalars(select(OrderItem).where(OrderItem.order_id.in_([o.id for o in orders])).order_by(OrderItem.id))).all():
        items[it.order_id].append(it)
    out: list[tuple[Order, list[OrderItem], str]] = []
    for o in orders:
        mine = items.get(o.id, [])
        if o.fulfilment == "collection":
            if o.collection_date == day:
                out.append((o, mine, "collection"))
            continue
        if o.chilled_date == day:
            out.append((o, [i for i in mine if i.range != "frozen"], "delivery"))
        if o.frozen_dispatch_date == day:
            out.append((o, [i for i in mine if i.range == "frozen"], "frozen"))
    return [t for t in out if t[1]]


async def day_options(ctx: Ctx) -> list[dict[str, Any]]:
    """The next 14 days with the number of orders due, so the date picker can point at busy days."""
    today = ctx.now.astimezone(LONDON).date()
    days = [(today + timedelta(days=i)).isoformat() for i in range(14)]
    counts: dict[str, int] = defaultdict(int)
    for col in (Order.collection_date, Order.chilled_date, Order.frozen_dispatch_date):
        rows = await ctx.session.execute(select(col, func.count()).where(col.in_(days), Order.payment_status == "paid", Order.status.in_(DUE_STATUSES)).group_by(col))
        for d, n in rows.all():
            counts[d] += int(n)
    return [{"date": d, "orders": counts.get(d, 0)} for d in days]


# ----------------------------------------------------------------- production


async def production(ctx: Ctx, day: str | None) -> dict[str, Any]:
    day = parse_day(day) or default_day(ctx)
    rows = await due(ctx, day)
    products = {p.id: p for p in (await ctx.session.scalars(select(Product))).all()}
    cats = await categories_admin.all_rows(ctx.session)
    cat_order = {c.key: (c.display_order, c.name) for c in cats}

    direct: dict[int, int] = defaultdict(int)
    via_bundle: dict[int, int] = defaultdict(int)
    order_sets: dict[int, set[int]] = defaultdict(set)
    bundles: dict[str, dict[str, Any]] = {}
    special: dict[tuple[str, str, str], int] = defaultdict(int)
    names: dict[int, str] = {}
    for o, items, _leg in rows:
        for it in items:
            if it.kind == "product":
                direct[it.ref_id] += it.quantity
                order_sets[it.ref_id].add(o.id)
                names[it.ref_id] = it.name
                continue
            b = bundles.setdefault(it.name, {"name": it.name, "qty": 0, "orders": set(), "parts": defaultdict(int)})
            b["qty"] += it.quantity
            b["orders"].add(o.id)
            for c in it.contents or []:
                n = c["qty"] * it.quantity
                via_bundle[c["productId"]] += n
                order_sets[c["productId"]].add(o.id)
                names[c["productId"]] = c.get("name", "")
                b["parts"][c.get("name", "")] += n
                if c.get("surchargePence"):
                    special[("Upgrade", c.get("name", ""), it.name)] += n
                elif c.get("addon"):
                    special[("Add-on", c.get("name", ""), c["addon"])] += n

    lines = []
    for pid in set(direct) | set(via_bundle):
        p = products.get(pid)
        key = p.category if p else ""
        lines.append(
            {
                "productId": pid,
                "name": p.name if p else names.get(pid, "Removed product"),
                "category": key,
                "categoryLabel": (next((c.name for c in cats if c.key == key), key.title()) if key else ""),
                "qty": direct[pid] + via_bundle[pid],
                "direct": direct[pid],
                "viaBundles": via_bundle[pid],
                "orders": len(order_sets[pid]),
                "sku": p.sku if p else "",
            }
        )
    lines.sort(key=lambda r: (cat_order.get(r["category"], (999, ""))[0], r["name"].lower()))
    run = await ctx.session.get(ProductionRun, day)
    return {
        "date": day,
        "dateLabel": day_label(day),
        "status": run.status if run else "planned",
        "statusLabel": RUN_STATUSES[run.status if run else "planned"],
        "statusUpdatedBy": run.updated_by if run else None,
        "statusUpdatedAt": iso(run.updated_at) if run else None,
        "statuses": [{"value": k, "label": v} for k, v in RUN_STATUSES.items()],
        "kpis": {"orders": len({o.id for o, _, _ in rows}), "products": len(lines), "portions": sum(r["qty"] for r in lines)},
        "products": lines,
        "bundles": [
            {"name": b["name"], "qty": b["qty"], "orders": len(b["orders"]), "parts": [{"name": n, "qty": q} for n, q in sorted(b["parts"].items())]}
            for b in sorted(bundles.values(), key=lambda b: b["name"])
        ],
        "special": [{"kind": k, "name": n, "label": label, "qty": q} for (k, n, label), q in sorted(special.items())],
        "days": await day_options(ctx),
    }


async def set_production_status(ctx: Ctx, staff: Staff, day: str, status: str) -> dict[str, Any]:
    day = parse_day(day) or ""
    if not day or status not in RUN_STATUSES:
        raise invalid_fields({"status": "Choose a valid production status."})
    run = await ctx.session.scalar(select(ProductionRun).where(ProductionRun.day == day).with_for_update())
    before = run.status if run else "planned"
    if run:
        run.status, run.updated_by, run.updated_at = status, staff.name, ctx.now
    else:
        ctx.session.add(ProductionRun(day=day, status=status, updated_by=staff.name, updated_at=ctx.now))
    audit.record(ctx, staff.id, "production.status", day, {"from": before, "to": status})
    await ctx.session.flush()
    return await production(ctx, day)


async def production_csv(ctx: Ctx, day: str | None) -> tuple[str, int, str]:
    p = await production(ctx, day)
    rows = [[p["date"], r["categoryLabel"], r["name"], r["direct"], r["viaBundles"], r["qty"], r["orders"]] for r in p["products"]]
    return to_csv(["Date", "Category", "Product", "Direct", "Via bundles", "Total portions", "Orders"], rows), len(rows), p["date"]


# -------------------------------------------------------------------- packing


def _lines(items: list[OrderItem]) -> list[dict[str, Any]]:
    return [
        {
            "name": i.name,
            "variant": i.variant_label,
            "qty": i.quantity,
            "contents": [
                {"name": c.get("name", ""), "qty": c.get("qty", 0) * i.quantity, "note": ("Upgrade" if c.get("surchargePence") else c.get("addon") or "")} for c in i.contents or []
            ],
        }
        for i in items
    ]


async def packing(ctx: Ctx, day: str | None) -> dict[str, Any]:
    day = parse_day(day) or default_day(ctx)
    rows = await due(ctx, day)
    groups: dict[str, list[dict[str, Any]]] = {"delivery": [], "collection": []}
    for o, items, leg in rows:
        slot = (o.collection_slot_label if leg == "collection" else o.chilled_slot_label if leg == "delivery" else "Frozen dispatch") or ""
        groups["collection" if leg == "collection" else "delivery"].append(
            {
                "orderId": o.id,
                "reference": o.reference,
                "name": o.name,
                "phone": o.phone,
                "postcode": o.address_postcode,
                "slot": slot,
                "leg": leg,
                "status": o.status,
                "statusLabel": orders_admin.STATUS_LABELS.get(o.status, o.status),
                "packingStatus": o.packing_status,
                "packingLabel": orders_admin.PACKING_LABELS[o.packing_status],
                "units": sum(i.quantity for i in items),
                "lines": _lines(items),
                "canPack": o.status in ("confirmed", "preparing"),
            }
        )

    def summary(lst: list[dict[str, Any]]) -> dict[str, int]:
        return {
            "count": len(lst),
            "awaiting": sum(x["packingStatus"] == "awaiting" for x in lst),
            "inProgress": sum(x["packingStatus"] == "in_progress" for x in lst),
            "packed": sum(x["packingStatus"] == "packed" for x in lst),
        }

    return {
        "date": day,
        "dateLabel": day_label(day),
        "delivery": {"orders": groups["delivery"], **summary(groups["delivery"])},
        "collection": {"orders": groups["collection"], **summary(groups["collection"])},
        "days": await day_options(ctx),
    }


async def start_packing(ctx: Ctx, staff: Staff, day: str, group: str) -> dict[str, Any]:
    day = parse_day(day) or ""
    if not day or group not in ("delivery", "collection"):
        raise ApiError("Choose a date and a group.", 422)
    for o, _items, leg in await due(ctx, day):
        if (leg == "collection") == (group == "collection") and o.packing_status == "awaiting" and o.status in ("confirmed", "preparing"):
            await orders_admin.set_packing(ctx, staff, o.id, "in_progress")
    return await packing(ctx, day)


# ------------------------------------------------------------------- delivery


async def delivery_ops(ctx: Ctx, day: str | None) -> dict[str, Any]:
    day = parse_day(day) or default_day(ctx)
    rows = await due(ctx, day)
    sched = ctx.config["chilledSchedule"]
    capacity = sched.get("capacityPerSlot") or 0
    stops, frozen, collections = [], [], 0
    per_slot: dict[str, int] = defaultdict(int)
    for o, items, leg in rows:
        if leg == "collection":
            collections += 1
            continue
        stop = {
            "orderId": o.id,
            "reference": o.reference,
            "name": o.name,
            "phone": o.phone,
            "address": ", ".join(x for x in (o.address_line1, o.address_line2, o.address_city) if x),
            "postcode": o.address_postcode,
            "slotId": o.chilled_slot_id if leg == "delivery" else None,
            "slot": (o.chilled_slot_label or "") if leg == "delivery" else "Frozen dispatch",
            "units": sum(i.quantity for i in items),
            "status": o.status,
            "statusLabel": orders_admin.STATUS_LABELS.get(o.status, o.status),
            "packingStatus": o.packing_status,
            "packingLabel": orders_admin.PACKING_LABELS[o.packing_status],
            "nextStatus": orders_admin.next_status(o) if leg == "delivery" else None,
            "nextLabel": orders_admin.NEXT_LABEL.get(orders_admin.next_status(o) or "") if leg == "delivery" else None,
            "leg": leg,
        }
        if leg == "delivery":
            stops.append(stop)
            per_slot[o.chilled_slot_id or ""] += 1
        else:
            frozen.append(stop)
    stops.sort(key=lambda s: ([x["id"] for x in sched["slots"]].index(s["slotId"]) if s["slotId"] in [x["id"] for x in sched["slots"]] else 99, s["postcode"], s["reference"]))
    return {
        "date": day,
        "dateLabel": day_label(day),
        "isDeliveryDay": js_weekday(date.fromisoformat(day)) in sched["deliveryWeekdays"],
        "kpis": {
            "stops": len(stops),
            "outForDelivery": sum(s["status"] == "dispatched" for s in stops),
            "delivered": sum(s["status"] == "delivered" for s in stops),
            "toDispatch": sum(s["status"] in ("confirmed", "preparing") for s in stops),
            "frozenDispatches": len(frozen),
            "collections": collections,
        },
        "slots": [{"id": s["id"], "label": s["label"], "orders": per_slot.get(s["id"], 0), "capacity": capacity} for s in sched["slots"]],
        "stops": stops,
        "frozen": frozen,
        "days": await day_options(ctx),
    }


async def delivery_csv(ctx: Ctx, day: str | None) -> tuple[str, int, str]:
    d = await delivery_ops(ctx, day)
    rows = [[d["date"], s["slot"], s["reference"], s["name"], s["phone"], s["address"], s["postcode"], s["units"], s["statusLabel"]] for s in d["stops"] + d["frozen"]]
    return to_csv(["Date", "Slot", "Reference", "Customer", "Phone", "Address", "Postcode", "Items", "Status"], rows), len(rows), d["date"]


# ------------------------------------------------------------ postcode coverage


def postcode_dto(r: ChilledPostcode) -> dict[str, Any]:
    return {"prefix": r.prefix, "label": r.label, "active": r.active}


async def postcodes(ctx: Ctx) -> dict[str, Any]:
    rows = (await ctx.session.scalars(select(ChilledPostcode).order_by(ChilledPostcode.prefix))).all()
    return {"postcodes": [postcode_dto(r) for r in rows], "active": sum(r.active for r in rows), "total": len(rows)}


async def add_postcode(ctx: Ctx, staff: Staff, body: dict[str, Any]) -> dict[str, Any]:
    prefix = js_trim(body["prefix"]).upper().replace(" ", "") if isinstance(body.get("prefix"), str) else ""
    label = js_trim(body["label"])[:80] if isinstance(body.get("label"), str) else ""
    if not PREFIX_RE.match(prefix):
        raise invalid_fields({"prefix": "Enter a postcode area (such as DY) or outward code (such as DY9)."})
    if await ctx.session.get(ChilledPostcode, prefix):
        raise invalid_fields({"prefix": "This postcode is already in the list."})
    row = ChilledPostcode(prefix=prefix, label=label, active=True)
    ctx.session.add(row)
    audit.record(ctx, staff.id, "delivery.postcode_add", prefix, {"label": label})
    return postcode_dto(row)


async def set_postcode_active(ctx: Ctx, staff: Staff, prefix: str, active: bool) -> dict[str, Any]:
    row = await ctx.session.scalar(select(ChilledPostcode).where(ChilledPostcode.prefix == prefix.upper()).with_for_update())
    if not row:
        raise ApiError("That postcode is not in the list.", 404)
    if row.active != active:
        row.active = active
        audit.record(ctx, staff.id, "delivery.postcode_on" if active else "delivery.postcode_off", row.prefix, {})
    return postcode_dto(row)
