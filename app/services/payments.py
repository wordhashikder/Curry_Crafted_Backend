"""Stripe payments for orders: hosted Checkout, webhook handling, return-page confirmation and refunds.

How an order is paid:
  1. create_order stores the order unpaid and asks Stripe for a hosted Checkout page for the exact total.
  2. The customer pays on Stripe's page. Browser redirects are never trusted as proof of payment.
  3. Stripe calls POST /api/v1/stripe/webhook (signature checked). checkout.session.completed marks the order paid
     through finalize_order, which is idempotent, so a duplicate or replayed event can't award points twice.
  4. If the webhook is late, the confirmation page asks us to look the session up directly at Stripe (sync_order).
Unpaid orders whose Checkout page has expired are released (stock goes back) by the expired event or sweep_stale.
"""

import logging
from datetime import timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert

from app.core.config import get_settings
from app.core.context import Ctx
from app.core.http import ApiError, invalid_fields
from app.models import Order, Payment, Refund, Staff, StripeEvent
from app.services import audit, notifications, stock, stripe_client
from app.services import orders as order_service
from app.services.csvutil import pounds, to_csv
from app.services.stripe_client import StripeError
from app.utils.dates import iso

log = logging.getLogger("payments")
PAGE_SIZE = 20
HANDLED = {
    "checkout.session.completed",
    "checkout.session.async_payment_succeeded",
    "checkout.session.async_payment_failed",
    "checkout.session.expired",
    "refund.created",
    "refund.updated",
    "refund.failed",
}


# ------------------------------------------------------------------ starting a payment


def _site() -> str:
    s = get_settings()
    base = s.public_site_url or (None if s.is_production else "http://localhost:3000")
    if not base:
        raise ApiError("Online payment isn't available right now. Please try again later.", 503)
    return base


def _description(items_count: int) -> str:
    return f"{items_count} item{'s' if items_count != 1 else ''} from Curry Crafted"


async def start_checkout(ctx: Ctx, order: Order, item_count: int) -> dict[str, Any]:
    """Creates the Checkout Session for a new unpaid order and returns the customer's redirect URL."""
    minutes = min(1440, max(30, get_settings().stripe_checkout_minutes))
    site = _site()
    try:
        session = await stripe_client.create_checkout_session(
            reference=order.reference,
            total_pence=order.total_pence,
            email=order.email,
            description=_description(item_count),
            success_url=f"{site}/checkout/confirmation/{order.reference}",
            cancel_url=f"{site}/checkout?payment=cancelled",
            expires_at=int((ctx.now + timedelta(minutes=minutes)).timestamp()),
        )
    except StripeError as exc:
        log.error("could not start checkout for %s: %s", order.reference, exc.code)
        raise ApiError("We couldn't start the secure payment page. You haven't been charged. Please try again.", 503) from None
    url = session.get("url")
    if not isinstance(session.get("id"), str) or not isinstance(url, str):
        raise ApiError("We couldn't start the secure payment page. You haven't been charged. Please try again.", 503)
    order.payment_mode = "stripe"
    ctx.session.add(Payment(order_id=order.id, session_id=session["id"], amount_pence=order.total_pence, status="pending", created_at=ctx.now, updated_at=ctx.now))
    await ctx.session.flush()
    return {"mode": "stripe", "url": url}


async def resume_checkout(ctx: Ctx, order: Order) -> dict[str, Any]:
    """The same order submitted again (double click, retry): hand back the still-open Stripe page."""
    payment = await ctx.session.scalar(select(Payment).where(Payment.order_id == order.id).order_by(Payment.id.desc()))
    if payment:
        try:
            session = await stripe_client.retrieve_session(payment.session_id)
        except StripeError:
            session = {}
        if session.get("status") == "open" and isinstance(session.get("url"), str):
            return {"mode": "stripe", "url": session["url"]}
    raise ApiError("This payment page has expired. Please review your basket and place the order again.", 409)


# ------------------------------------------------------------------ applying what Stripe tells us


async def _order_for(ctx: Ctx, session: dict[str, Any]) -> tuple[Order | None, Payment | None]:
    payment = await ctx.session.scalar(select(Payment).where(Payment.session_id == str(session.get("id", ""))).with_for_update())
    if not payment:
        return None, None
    order = await ctx.session.scalar(select(Order).where(Order.id == payment.order_id).with_for_update())
    return order, payment


def _card(session: dict[str, Any]) -> tuple[str | None, str | None]:
    """Brand and last four digits only (never a full number), when the session was fetched with the charge expanded."""
    pi = session.get("payment_intent")
    charge = pi.get("latest_charge") if isinstance(pi, dict) else None
    card = ((charge or {}).get("payment_method_details") or {}).get("card") if isinstance(charge, dict) else None
    if isinstance(card, dict):
        return (str(card.get("brand"))[:30] if card.get("brand") else None), (str(card.get("last4"))[:4] if card.get("last4") else None)
    return None, None


def _intent_id(session: dict[str, Any]) -> str | None:
    pi = session.get("payment_intent")
    value = pi.get("id") if isinstance(pi, dict) else pi
    return value if isinstance(value, str) and value else None


async def apply_paid(ctx: Ctx, session: dict[str, Any], *, verified: bool) -> Order | None:
    """The customer has paid. Idempotent: calling it twice for the same session changes nothing the second time."""
    order, payment = await _order_for(ctx, session)
    if not order or not payment:
        log.warning("paid session %s matches no payment", session.get("id"))
        return None
    # The amount Stripe took must equal what we asked for; anything else is held for a human to look at.
    if session.get("amount_total") != payment.amount_pence or str(session.get("currency", "gbp")).lower() != "gbp":
        log.error("amount mismatch on %s: stripe=%s ours=%s", order.reference, session.get("amount_total"), payment.amount_pence)
        payment.status = "failed"
        payment.updated_at = ctx.now
        return order
    if payment.status != "succeeded":
        payment.status = "succeeded"
        payment.paid_at = ctx.now
    payment.payment_intent_id = payment.payment_intent_id or _intent_id(session)
    brand, last4 = _card(session)
    payment.method_brand = payment.method_brand or brand
    payment.method_last4 = payment.method_last4 or last4
    payment.webhook_verified = payment.webhook_verified or verified
    payment.updated_at = ctx.now
    if order.status == "cancelled":
        # Paid after the order was cancelled: leave the order alone and let Finance refund it from the Refunds page.
        log.warning("payment received for cancelled order %s", order.reference)
        return order
    order.payment_mode = "stripe"
    await order_service.finalize_order(ctx, order)
    return order


async def release_unpaid(ctx: Ctx, session: dict[str, Any]) -> Order | None:
    """The Checkout page expired (or the payment failed): free the stock and close the order. Paid orders are never touched."""
    order, payment = await _order_for(ctx, session)
    if not order or not payment:
        return None
    if payment.status != "succeeded":
        payment.status = "expired"
        payment.updated_at = ctx.now
    if order.payment_status != "paid" and order.status == "pending_payment":
        await stock.restore_stock(ctx, (await order_service.items_of(ctx, [order.id]))[order.id])
        order.status = "cancelled"
        order.payment_status = "failed"
    return order


async def _apply_refund_object(ctx: Ctx, refund: dict[str, Any]) -> None:
    """A refund created or changed at Stripe, including ones made directly in the Stripe dashboard."""
    stripe_id, intent = refund.get("id"), refund.get("payment_intent")
    if not isinstance(stripe_id, str) or not isinstance(intent, str):
        return
    payment = await ctx.session.scalar(select(Payment).where(Payment.payment_intent_id == intent).with_for_update())
    if not payment:
        return
    order = await ctx.session.scalar(select(Order).where(Order.id == payment.order_id).with_for_update())
    amount = refund.get("amount")
    status = {"succeeded": "succeeded", "pending": "pending", "requires_action": "pending"}.get(str(refund.get("status")), "failed")
    row = await ctx.session.scalar(select(Refund).where(Refund.stripe_refund_id == stripe_id).with_for_update())
    if row is None:
        if not order or not isinstance(amount, int) or status == "failed":
            return
        remaining = order.total_pence - order.refunded_pence
        amount = min(amount, remaining)
        if amount <= 0:
            return
        ctx.session.add(Refund(order_id=order.id, payment_id=payment.id, amount_pence=amount, reason="Issued in the Stripe dashboard", status=status, stripe_refund_id=stripe_id, created_at=ctx.now))
        order.refunded_pence += amount
        _after_refund(order)
        audit.record(ctx, None, "refund.stripe_dashboard", order.reference, {"amountPence": amount, "refund": stripe_id})
        return
    if row.status != "failed" and status == "failed" and order:
        order.refunded_pence = max(0, order.refunded_pence - row.amount_pence)  # money didn't leave after all
        if order.status == "refunded" and order.refunded_pence < order.total_pence:
            order.status = "confirmed"
        row.failure = "Stripe could not complete this refund."
    row.status = status


def _after_refund(order: Order) -> None:
    if order.refunded_pence >= order.total_pence and order.status not in ("cancelled", "refunded"):
        order.status = "refunded"


async def handle_event(ctx: Ctx, event: dict[str, Any]) -> str:
    """Processes one verified event. Returns "processed", "duplicate" or "ignored"."""
    etype = event["type"]
    inserted = await ctx.session.scalar(
        insert(StripeEvent).values(id=event["id"], type=etype[:80], outcome="processed" if etype in HANDLED else "ignored").on_conflict_do_nothing().returning(StripeEvent.id)
    )
    if inserted is None:
        return "duplicate"  # already handled: Stripe retries, and sometimes sends twice
    if etype not in HANDLED:
        return "ignored"
    obj = (event.get("data") or {}).get("object")
    if not isinstance(obj, dict):
        return "ignored"
    if etype in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
        if obj.get("payment_status") == "paid":
            order = await apply_paid(ctx, obj, verified=True)
            if order:
                await _enrich_card_details(ctx, obj)
    elif etype in ("checkout.session.expired", "checkout.session.async_payment_failed"):
        await release_unpaid(ctx, obj)
    else:
        await _apply_refund_object(ctx, obj)
    return "processed"


async def _enrich_card_details(ctx: Ctx, session: dict[str, Any]) -> None:
    """Webhook payloads don't include the card's brand; fetch it once, best effort (a failure changes nothing)."""
    try:
        full = await stripe_client.retrieve_session(str(session["id"]))
    except StripeError:
        return
    brand, last4 = _card(full)
    payment = await ctx.session.scalar(select(Payment).where(Payment.session_id == str(session["id"])))
    if payment and brand:
        payment.method_brand, payment.method_last4 = payment.method_brand or brand, payment.method_last4 or last4


async def sync_order(ctx: Ctx, order: Order) -> None:
    """Customer is back from Stripe and the webhook may not have arrived yet: ask Stripe directly. Stripe is the authority."""
    if order.payment_mode != "stripe" or order.payment_status == "paid" or not stripe_client.enabled():
        return
    payment = await ctx.session.scalar(select(Payment).where(Payment.order_id == order.id).order_by(Payment.id.desc()))
    if not payment or payment.status == "succeeded":
        return
    try:
        session = await stripe_client.retrieve_session(payment.session_id)
    except StripeError:
        return
    if session.get("payment_status") == "paid":
        await apply_paid(ctx, session, verified=False)
    elif session.get("status") == "expired":
        await release_unpaid(ctx, session)


async def sweep_stale(ctx: Ctx, limit: int = 20) -> None:
    """Safety net for a missed expiry webhook: look at old unpaid Stripe orders and settle them."""
    if not stripe_client.enabled():
        return
    cutoff = ctx.now - timedelta(minutes=min(1440, max(30, get_settings().stripe_checkout_minutes)) + 5)
    stale = (
        await ctx.session.scalars(
            select(Order).join(Payment, Payment.order_id == Order.id).where(Order.payment_mode == "stripe", Order.status == "pending_payment", Order.created_at < cutoff, Payment.status == "pending").limit(limit)
        )
    ).all()
    for order in stale:
        await sync_order(ctx, order)


async def close_open_session(ctx: Ctx, order: Order) -> None:
    """Staff cancelled an unpaid order: close its Stripe page so nobody can pay for a cancelled order."""
    if order.payment_mode != "stripe" or order.payment_status == "paid":
        return
    payment = await ctx.session.scalar(select(Payment).where(Payment.order_id == order.id, Payment.status == "pending"))
    if payment:
        await stripe_client.expire_session(payment.session_id)
        payment.status = "expired"
        payment.updated_at = ctx.now


# ------------------------------------------------------------------ refunds


def refund_ref(r: Refund) -> str:
    return f"RF-{r.id:05d}"


def _refund_dto(r: Refund, order: Order, staff_name: str | None) -> dict[str, Any]:
    return {
        "id": r.id,
        "ref": refund_ref(r),
        "orderId": order.id,
        "orderRef": order.reference,
        "customer": order.name,
        "amountPence": r.amount_pence,
        "reason": r.reason,
        "status": r.status,
        "failure": r.failure,
        "issuedBy": staff_name or ("Stripe dashboard" if r.stripe_refund_id and not r.issued_by else None),
        "createdAt": iso(r.created_at),
    }


async def refund_order(ctx: Ctx, staff: Staff, order_id: int, amount_pence: Any, reason: Any) -> dict[str, Any]:
    order = await ctx.session.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if not order:
        raise ApiError("We couldn't find that order.", 404)
    payment = await ctx.session.scalar(select(Payment).where(Payment.order_id == order.id, Payment.status == "succeeded").with_for_update())
    if order.payment_mode != "stripe" or not payment or not payment.payment_intent_id:
        raise ApiError("Only orders paid through Stripe can be refunded here.", 409)
    remaining = order.total_pence - order.refunded_pence
    fields: dict[str, str] = {}
    note = reason.strip() if isinstance(reason, str) else ""
    if len(note) < 3:
        fields["reason"] = "Add a short reason for this refund."
    elif len(note) > 400:
        fields["reason"] = "Please keep the reason under 400 characters."
    amount = remaining if amount_pence is None else amount_pence
    if isinstance(amount, bool) or not isinstance(amount, int):
        fields["amount"] = "Enter the amount to refund."
    elif amount < 1:
        fields["amount"] = "Enter an amount above £0.00."
    elif amount > remaining:
        fields["amount"] = f"Only £{remaining / 100:,.2f} of this order can still be refunded."
    if fields:
        raise invalid_fields(fields)
    assert isinstance(amount, int)
    if not stripe_client.enabled():
        raise ApiError("Stripe isn't connected, so refunds can't be sent right now.", 503)

    row = Refund(order_id=order.id, payment_id=payment.id, amount_pence=amount, reason=note, status="pending", issued_by=staff.id, created_at=ctx.now)
    ctx.session.add(row)
    await ctx.session.flush()
    try:
        result = await stripe_client.create_refund(payment_intent_id=payment.payment_intent_id, amount_pence=amount, idempotency_key=f"refund-{row.id}-{order.reference}", reference=order.reference, reason=note)
    except StripeError as exc:
        row.status, row.failure = "failed", exc.message[:200]
        audit.record(ctx, staff.id, "refund.failed", order.reference, {"amountPence": amount, "error": exc.code})
        await ctx.session.commit()  # keep the record of the failed attempt
        raise ApiError(f"Stripe couldn't process this refund: {exc.message}", 502) from None
    row.stripe_refund_id = result.get("id") if isinstance(result.get("id"), str) else None
    row.status = "succeeded" if result.get("status") == "succeeded" else "pending"
    was_open = order.status in ("pending_payment", "confirmed", "preparing")
    order.refunded_pence += amount
    full = order.refunded_pence >= order.total_pence
    if full and was_open:
        await stock.restore_stock(ctx, (await order_service.items_of(ctx, [order.id]))[order.id])  # nothing will be delivered
    _after_refund(order)
    audit.record(ctx, staff.id, "refund.create", order.reference, {"amountPence": amount, "full": full, "refund": row.stripe_refund_id})
    if order.customer_id:
        await notifications.notify(
            ctx, order.customer_id, f"refund:{row.id}", "order_completed", f"Refund for order {order.reference}", f"£{amount / 100:,.2f} is being returned to your original payment method. Banks usually take 5-10 days.", ctx.now
        )
    await ctx.session.flush()
    return _refund_dto(row, order, staff.name)


# ------------------------------------------------------------------ admin reads

PAYMENT_STATUS = ("pending", "succeeded", "failed", "expired")


def _method(p: Payment) -> str:
    if p.method_brand and p.method_last4:
        return f"{p.method_brand.title()} ending {p.method_last4}"
    return "Card" if p.status == "succeeded" else "—"


def _payment_dto(p: Payment, o: Order) -> dict[str, Any]:
    refunded = o.refunded_pence
    return {
        "id": p.id,
        "orderId": o.id,
        "orderRef": o.reference,
        "customer": o.name,
        "method": _method(p),
        "amountPence": p.amount_pence,
        "status": p.status,
        "refundedPence": refunded,
        "refundState": "full" if refunded >= o.total_pence and refunded else ("partial" if refunded else "none"),
        "webhook": "verified" if p.webhook_verified else ("confirmed_at_stripe" if p.status == "succeeded" else "waiting"),
        "intent": p.payment_intent_id,
        "createdAt": iso(p.created_at),
        "paidAt": iso(p.paid_at),
    }


def _payment_filters(q: str, status: str):
    conds = []
    needle = q.strip()[:80]
    if needle:
        like = f"%{needle.replace('%', r'\%').replace('_', r'\_')}%"
        conds.append(or_(Order.reference.ilike(like), Order.name.ilike(like), Order.email.ilike(like), Payment.payment_intent_id.ilike(like)))
    if status in PAYMENT_STATUS:
        conds.append(Payment.status == status)
    return conds


def status_block() -> dict[str, Any]:
    return {"connected": stripe_client.enabled(), "mode": stripe_client.mode(), "webhookSecretSet": stripe_client.webhook_ready()}


async def list_payments(ctx: Ctx, q: str, status: str, page: int) -> dict[str, Any]:
    await sweep_stale(ctx)
    conds = _payment_filters(q, status)
    base = select(Payment, Order).join(Order, Order.id == Payment.order_id).where(*conds)
    total = int(await ctx.session.scalar(select(func.count()).select_from(Payment).join(Order, Order.id == Payment.order_id).where(*conds)) or 0)
    rows = (await ctx.session.execute(base.order_by(Payment.created_at.desc(), Payment.id.desc()).limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE))).all()
    sums = (await ctx.session.execute(select(Payment.status, func.count(), func.coalesce(func.sum(Payment.amount_pence), 0)).group_by(Payment.status))).all()
    by = {s: (int(n), int(a)) for s, n, a in sums}
    refunded = int(await ctx.session.scalar(select(func.coalesce(func.sum(Refund.amount_pence), 0)).where(Refund.status != "failed")) or 0)
    return {
        "payments": [_payment_dto(p, o) for p, o in rows],
        "total": total,
        "page": page,
        "pages": max(1, -(-total // PAGE_SIZE)),
        "summary": {
            "collectedPence": by.get("succeeded", (0, 0))[1],
            "collectedCount": by.get("succeeded", (0, 0))[0],
            "refundedPence": refunded,
            "pendingCount": by.get("pending", (0, 0))[0],
            "problemCount": by.get("failed", (0, 0))[0],
        },
        "stripe": status_block(),
    }


async def export_payments(ctx: Ctx, q: str, status: str) -> tuple[str, int]:
    rows = (await ctx.session.execute(select(Payment, Order).join(Order, Order.id == Payment.order_id).where(*_payment_filters(q, status)).order_by(Payment.created_at.desc()).limit(5000))).all()
    header = ["Order", "Customer", "Method", "Amount (GBP)", "Refunded (GBP)", "Status", "Webhook", "Stripe payment", "Created", "Paid"]
    body = [[o.reference, o.name, _method(p), pounds(p.amount_pence), pounds(o.refunded_pence), p.status, _payment_dto(p, o)["webhook"], p.payment_intent_id or "", iso(p.created_at), iso(p.paid_at) or ""] for p, o in rows]
    return to_csv(header, body), len(body)


async def list_refunds(ctx: Ctx, q: str, page: int) -> dict[str, Any]:
    conds = []
    needle = q.strip()[:80]
    if needle:
        like = f"%{needle.replace('%', r'\%').replace('_', r'\_')}%"
        conds.append(or_(Order.reference.ilike(like), Order.name.ilike(like), Refund.reason.ilike(like)))
    total = int(await ctx.session.scalar(select(func.count()).select_from(Refund).join(Order, Order.id == Refund.order_id).where(*conds)) or 0)
    rows = (
        await ctx.session.execute(
            select(Refund, Order, Staff.name).join(Order, Order.id == Refund.order_id).outerjoin(Staff, Staff.id == Refund.issued_by).where(*conds).order_by(Refund.created_at.desc(), Refund.id.desc()).limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE)
        )
    ).all()
    refunded = int(await ctx.session.scalar(select(func.coalesce(func.sum(Refund.amount_pence), 0)).where(Refund.status != "failed")) or 0)
    return {
        "refunds": [_refund_dto(r, o, name) for r, o, name in rows],
        "total": total,
        "page": page,
        "pages": max(1, -(-total // PAGE_SIZE)),
        "refundedPence": refunded,
        "stripe": status_block(),
    }


async def export_refunds(ctx: Ctx) -> tuple[str, int]:
    rows = (await ctx.session.execute(select(Refund, Order, Staff.name).join(Order, Order.id == Refund.order_id).outerjoin(Staff, Staff.id == Refund.issued_by).order_by(Refund.created_at.desc()).limit(5000))).all()
    header = ["Refund", "Order", "Customer", "Amount (GBP)", "Reason", "Status", "Issued by", "Date"]
    body = [[refund_ref(r), o.reference, o.name, pounds(r.amount_pence), r.reason, r.status, name or "", iso(r.created_at)] for r, o, name in rows]
    return to_csv(header, body), len(body)


async def refundable_orders(ctx: Ctx, q: str) -> list[dict[str, Any]]:
    """Paid Stripe orders that still have money left to refund, for the "Initiate refund" picker."""
    conds = [Order.payment_mode == "stripe", Order.payment_status == "paid", Order.refunded_pence < Order.total_pence]
    needle = q.strip()[:80]
    if needle:
        like = f"%{needle.replace('%', r'\%').replace('_', r'\_')}%"
        conds.append(or_(Order.reference.ilike(like), Order.name.ilike(like), Order.email.ilike(like)))
    rows = (await ctx.session.scalars(select(Order).where(*conds).order_by(Order.paid_at.desc().nulls_last()).limit(12))).all()
    return [{"id": o.id, "reference": o.reference, "customer": o.name, "totalPence": o.total_pence, "refundedPence": o.refunded_pence, "remainingPence": o.total_pence - o.refunded_pence, "paidAt": iso(o.paid_at)} for o in rows]


async def order_payment(ctx: Ctx, order_id: int) -> dict[str, Any] | None:
    """Payment and refunds for one order, for the order detail drawer."""
    row = (await ctx.session.execute(select(Payment, Order).join(Order, Order.id == Payment.order_id).where(Order.id == order_id).order_by(Payment.id.desc()).limit(1))).first()
    if not row:
        return None
    refunds = (await ctx.session.execute(select(Refund, Order, Staff.name).join(Order, Order.id == Refund.order_id).outerjoin(Staff, Staff.id == Refund.issued_by).where(Refund.order_id == order_id).order_by(Refund.id))).all()
    return {"payment": _payment_dto(*row), "refunds": [_refund_dto(r, o, n) for r, o, n in refunds]}
