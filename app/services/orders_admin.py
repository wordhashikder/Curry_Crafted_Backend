"""Admin All Orders module: find orders, move them through the workflow, cancel them, and export them.

Workflow (the status the customer sees):
    delivery   confirmed -> preparing -> dispatched -> delivered
    collection confirmed -> preparing -> ready      -> collected
Orders only move forward one step at a time, or are cancelled while nobody has dispatched them (pending payment,
confirmed, preparing). Cancelling puts tracked stock back. It does not refund: money goes back from the Refunds page (Finance), which also
sets "refunded". Packing status is the kitchen's own flag, kept
next to the order status (see set_packing).
"""

from typing import Any

from sqlalchemy import func, or_, select

from app.core.context import Ctx
from app.core.http import ApiError
from app.models import AuditLog, Customer, Order, OrderItem, Staff
from app.services import audit, notifications, payments, stock
from app.services.csvutil import pounds, to_csv
from app.services.dashboard import STATUS_LABELS
from app.utils.dates import LONDON, iso

PAGE_SIZE = 20
STATUS_FILTERS = ("pending_payment", "confirmed", "preparing", "dispatched", "ready", "delivered", "collected", "cancelled", "refunded")
PAYMENT_LABELS = {"paid": "Paid", "unpaid": "Unpaid", "failed": "Failed"}
PACKING_LABELS = {"awaiting": "Awaiting", "in_progress": "Packing", "packed": "Packed"}
FLOW = {
    "delivery": ["confirmed", "preparing", "dispatched", "delivered"],
    "collection": ["confirmed", "preparing", "ready", "collected"],
}
CANCELLABLE = ("pending_payment", "confirmed", "preparing")
NEXT_LABEL = {"preparing": "Start preparing", "dispatched": "Out for delivery", "ready": "Ready for collection", "delivered": "Mark delivered", "collected": "Mark collected"}
HISTORY_ACTIONS = ("orders.status", "orders.packing", "orders.cancel")


def fulfil_date(o: Order) -> str | None:
    return o.collection_date or o.chilled_date or o.frozen_dispatch_date


def fulfil_slot(o: Order) -> str:
    return (o.collection_slot_label if o.fulfilment == "collection" else o.chilled_slot_label) or ""


def next_status(o: Order) -> str | None:
    flow = FLOW.get(o.fulfilment, FLOW["delivery"])
    if o.payment_status != "paid" or o.status not in flow:
        return None
    i = flow.index(o.status)
    return flow[i + 1] if i + 1 < len(flow) else None


def dto(o: Order, items: list[OrderItem] | None = None, item_count: int | None = None) -> dict[str, Any]:
    nxt = next_status(o)
    return {
        "id": o.id,
        "reference": o.reference,
        "customer": {"id": o.customer_id, "name": o.name, "email": o.email, "guest": o.customer_id is None},
        "fulfilment": o.fulfilment,
        "date": fulfil_date(o),
        "slot": fulfil_slot(o),
        "items": item_count if item_count is not None else sum(i.quantity for i in items or []),
        "totalPence": o.total_pence,
        "status": o.status,
        "statusLabel": STATUS_LABELS.get(o.status, o.status.replace("_", " ").title()),
        "payment": o.payment_status,
        "paymentLabel": PAYMENT_LABELS.get(o.payment_status, o.payment_status.title()),
        "packingStatus": o.packing_status,
        "packingLabel": PACKING_LABELS.get(o.packing_status, o.packing_status),
        "nextStatus": nxt,
        "nextLabel": NEXT_LABEL.get(nxt) if nxt else None,
        "canCancel": o.status in CANCELLABLE,
        "createdAt": iso(o.created_at),
    }


def _date_expr():
    return func.coalesce(Order.collection_date, Order.chilled_date, Order.frozen_dispatch_date)


def _filters(ctx: Ctx, q: str, status: str, payment: str, fulfilment: str, when: str):
    conds = []
    needle = q.strip()[:80]
    if needle:
        like = f"%{needle.replace('%', r'\%').replace('_', r'\_')}%"
        conds.append(or_(Order.reference.ilike(like), Order.name.ilike(like), Order.email.ilike(like), Order.address_postcode.ilike(like), Order.phone.ilike(like)))
    if status in STATUS_FILTERS:
        conds.append(Order.status == status)
    if payment in PAYMENT_LABELS:
        conds.append(Order.payment_status == payment)
    if fulfilment in FLOW:
        conds.append(Order.fulfilment == fulfilment)
    today = ctx.now.astimezone(LONDON).date().isoformat()
    d = _date_expr()
    if when == "today":
        conds.append(d == today)
    elif when == "upcoming":
        conds.append(d > today)
    elif when == "past":
        conds.append(d < today)
    elif len(when) == 10 and when[4] == "-" and when[7] == "-":
        conds.append(d == when)
    return conds


def _base(conds):
    return select(Order).where(*conds)


async def list_page(ctx: Ctx, q: str, status: str, payment: str, fulfilment: str, when: str, page: int) -> dict[str, Any]:
    conds = _filters(ctx, q, status, payment, fulfilment, when)
    total = int(await ctx.session.scalar(select(func.count()).select_from(Order).where(*conds)) or 0)
    rows = (await ctx.session.scalars(_base(conds).order_by(Order.created_at.desc(), Order.id.desc()).limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE))).all()
    counts = await _item_counts(ctx, [o.id for o in rows])
    today = ctx.now.astimezone(LONDON).date().isoformat()
    todays = int(await ctx.session.scalar(select(func.count()).select_from(Order).where(_date_expr() == today, Order.payment_status == "paid", Order.status != "cancelled")) or 0)
    return {
        "orders": [dto(o, item_count=counts.get(o.id, 0)) for o in rows],
        "total": total,
        "page": page,
        "pages": max(1, -(-total // PAGE_SIZE)),
        "today": today,
        "todaysOrders": todays,
        "statuses": [{"value": s, "label": STATUS_LABELS[s]} for s in STATUS_FILTERS],
    }


async def _item_counts(ctx: Ctx, ids: list[int]) -> dict[int, int]:
    if not ids:
        return {}
    rows = await ctx.session.execute(select(OrderItem.order_id, func.sum(OrderItem.quantity)).where(OrderItem.order_id.in_(ids)).group_by(OrderItem.order_id))
    return {oid: int(n or 0) for oid, n in rows.all()}


async def export_csv(ctx: Ctx, q: str, status: str, payment: str, fulfilment: str, when: str) -> tuple[str, int]:
    conds = _filters(ctx, q, status, payment, fulfilment, when)
    rows = (await ctx.session.scalars(_base(conds).order_by(Order.created_at.desc(), Order.id.desc()).limit(5000))).all()
    counts = await _item_counts(ctx, [o.id for o in rows])
    header = ["Reference", "Placed", "Customer", "Email", "Phone", "Postcode", "Fulfilment", "Date", "Slot", "Items", "Total (GBP)", "Status", "Payment", "Packing", "Guest"]
    body = [
        [
            o.reference,
            iso(o.created_at),
            o.name,
            o.email,
            o.phone,
            o.address_postcode,
            o.fulfilment,
            fulfil_date(o) or "",
            fulfil_slot(o),
            counts.get(o.id, 0),
            pounds(o.total_pence),
            STATUS_LABELS.get(o.status, o.status),
            PAYMENT_LABELS.get(o.payment_status, o.payment_status),
            PACKING_LABELS.get(o.packing_status, ""),
            "yes" if o.customer_id is None else "no",
        ]
        for o in rows
    ]
    return to_csv(header, body), len(rows)


async def get(ctx: Ctx, order_id: int, *, lock: bool = False) -> Order:
    stmt = select(Order).where(Order.id == order_id)
    if lock:
        stmt = stmt.with_for_update()
    o = await ctx.session.scalar(stmt)
    if not o:
        raise ApiError("That order no longer exists.", 404)
    return o


async def items_of(ctx: Ctx, order_id: int) -> list[OrderItem]:
    return list((await ctx.session.scalars(select(OrderItem).where(OrderItem.order_id == order_id).order_by(OrderItem.id))).all())


async def detail(ctx: Ctx, order_id: int) -> dict[str, Any]:
    o = await get(ctx, order_id)
    items = await items_of(ctx, o.id)
    base = dto(o, items)
    history = (
        await ctx.session.execute(
            select(AuditLog, Staff.name)
            .outerjoin(Staff, Staff.id == AuditLog.staff_id)
            .where(AuditLog.target == o.reference, AuditLog.action.in_(HISTORY_ACTIONS))
            .order_by(AuditLog.id.desc())
            .limit(30)
        )
    ).all()
    customer = await ctx.session.get(Customer, o.customer_id) if o.customer_id else None
    return {
        **base,
        "phone": o.phone,
        "paymentMode": o.payment_mode,
        "refundedPence": o.refunded_pence,
        "address": {"line1": o.address_line1, "line2": o.address_line2, "city": o.address_city, "postcode": o.address_postcode},
        "customerSince": iso(customer.created_at) if customer else None,
        "frozenDispatchDate": o.frozen_dispatch_date,
        "frozenEstimate": o.frozen_estimate,
        "chilledDate": o.chilled_date,
        "collectionDate": o.collection_date,
        "lines": [
            {
                "name": i.name,
                "variant": i.variant_label,
                "kind": i.kind,
                "range": i.range,
                "quantity": i.quantity,
                "unitPence": i.unit_price_pence,
                "totalPence": i.line_total_pence,
                "contents": [
                    {"name": c.get("name", ""), "qty": c.get("qty", 0), "included": bool(c.get("included")), "surchargePence": c.get("surchargePence"), "addon": c.get("addon")}
                    for c in i.contents or []
                ],
            }
            for i in items
        ],
        "pricing": {
            "subtotalPence": o.subtotal_pence,
            "discountPence": o.discount_pence,
            "promoCode": o.promo_code,
            "rewardDiscountPence": o.reward_discount_pence,
            "chilledDeliveryPence": o.chilled_delivery_pence,
            "frozenDeliveryPence": o.frozen_delivery_pence,
            "totalPence": o.total_pence,
        },
        "paidAt": iso(o.paid_at),
        "history": [{"at": iso(a.created_at), "by": name or "Staff", "action": a.action, "detail": a.detail or {}} for a, name in history],
    }


async def _move(ctx: Ctx, staff: Staff, o: Order, target: str, note: str = "") -> None:
    before = o.status
    o.status = target
    if target in ("dispatched", "ready", "delivered", "collected"):
        o.packing_status = "packed"
    audit.record(ctx, staff.id, "orders.status", o.reference, {"from": before, "to": target})
    await ctx.session.flush()
    await notifications.order_status_changed(ctx, o)


async def advance(ctx: Ctx, staff: Staff, order_id: int) -> Order:
    o = await get(ctx, order_id, lock=True)
    nxt = next_status(o)
    if not nxt:
        raise ApiError("This order has no next step." if o.payment_status == "paid" else "This order hasn't been paid yet.", 409)
    await _move(ctx, staff, o, nxt)
    return o


async def set_status(ctx: Ctx, staff: Staff, order_id: int, target: str, note: str = "") -> Order:
    o = await get(ctx, order_id, lock=True)
    if target == "cancelled":
        return await cancel(ctx, staff, o, note)
    if target != next_status(o):
        raise ApiError(f"A {STATUS_LABELS.get(o.status, o.status).lower()} order can't be moved to that status.", 409)
    await _move(ctx, staff, o, target)
    return o


async def cancel(ctx: Ctx, staff: Staff, o: Order, note: str) -> Order:
    if o.status not in CANCELLABLE:
        raise ApiError("Only orders that haven't been dispatched or collected can be cancelled.", 409)
    before = o.status
    await payments.close_open_session(ctx, o)  # an unpaid order's Stripe page is closed so nobody can pay for it afterwards
    await stock.restore_stock(ctx, await items_of(ctx, o.id))
    o.status = "cancelled"
    audit.record(ctx, staff.id, "orders.cancel", o.reference, {"from": before, "paid": o.payment_status == "paid", "note": note[:300]})
    return o


async def set_packing(ctx: Ctx, staff: Staff, order_id: int, value: str) -> Order:
    o = await get(ctx, order_id, lock=True)
    if value not in PACKING_LABELS:
        raise ApiError("Invalid packing status.", 422)
    if o.payment_status != "paid" or o.status not in ("confirmed", "preparing"):
        raise ApiError("Packing can only be updated for paid orders that are confirmed or being prepared.", 409)
    if o.packing_status != value:
        before = o.packing_status
        o.packing_status = value
        audit.record(ctx, staff.id, "orders.packing", o.reference, {"from": before, "to": value})
        if value in ("in_progress", "packed") and o.status == "confirmed":
            o.status = "preparing"  # starting to pack is the start of preparation
            audit.record(ctx, staff.id, "orders.status", o.reference, {"from": "confirmed", "to": "preparing"})
            await ctx.session.flush()
            await notifications.order_status_changed(ctx, o)
    return o
