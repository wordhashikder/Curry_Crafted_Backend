"""Orders and (demo) payments: creation, idempotent completion, loyalty and referral awards, reorder."""

import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy import text as sql_text

from app.core.context import Ctx
from app.core.http import ApiError
from app.core.security import random_code
from app.models import Address, Customer, Order, OrderItem, Referral, RewardTransaction
from app.services import notifications, stripe_client
from app.services.catalog import check_postcode, get_bundles, get_products
from app.services.pricing import build_quote
from app.services.rewards import reward_balance
from app.services.schedule import collection_slots_taken, get_chilled_dates, get_collection_dates, get_frozen_estimate, slots_taken
from app.services.stock import take_stock
from app.utils.coerce import EMAIL_RE, PHONE_RE, Json, num, obj, text, whole
from app.utils.dates import add_months, iso


def _payment_for(order: Order, payment: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"reference": order.reference, "totalPence": order.total_pence, "paid": order.payment_status == "paid", "postcode": order.address_postcode, "payment": payment or {"mode": "demo"}}


async def _lock(ctx: Ctx, key: str) -> None:
    """Transaction-scoped lock so two checkouts can't both take the last place in a slot."""
    await ctx.session.execute(sql_text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": key})


async def _fresh_count(ctx: Ctx, kind: str, day: str, slot_id: str) -> int:
    ctx.cache.pop(f"slots:{kind}", None)
    return await (slots_taken(ctx, day, slot_id) if kind == "chilled" else collection_slots_taken(ctx, day, slot_id))


async def create_order(ctx: Ctx, body: Json, customer: Customer | None) -> dict[str, Any]:
    """Validates, re-prices and stores an unpaid order. Raises ApiError with the original messages."""
    config = ctx.config
    if not customer and not config["guestCheckout"]:
        raise ApiError("Please sign in to place an order.", 401)

    cust = obj(body.get("customer"))
    addr = obj(body.get("address"))
    name = text(cust.get("name"), 120)
    email = text(cust.get("email"), 200).lower()
    phone = text(cust.get("phone"), 30)
    line1 = text(addr.get("line1"), 160)
    line2 = text(addr.get("line2"), 160)
    city = text(addr.get("city"), 80)
    idempotency_key = text(body.get("idempotencyKey"), 80)
    # Click & Collect: collected from the kitchen, so no delivery address or postcode is needed or stored.
    raw_fulfilment = body.get("fulfilment")
    if raw_fulfilment not in (None, "delivery", "collection"):
        raise ApiError("Choose either delivery or Click & Collect.", 422)
    collecting = raw_fulfilment == "collection"
    if collecting and not config["collection"]["enabled"]:
        raise ApiError("Click & Collect isn't available right now. Please choose delivery instead.", 409)

    fields: dict[str, str] = {}
    if len(name) < 2:
        fields["name"] = "Enter your full name."
    if not EMAIL_RE.match(email):
        fields["email"] = "Enter a valid email address."
    if not PHONE_RE.match(phone):
        fields["phone"] = "Enter a valid telephone number."
    postcode = ""
    if not collecting:
        if len(line1) < 3:
            fields["line1"] = "Enter the first line of your address."
        if len(city) < 2:
            fields["city"] = "Enter your town or city."
        pc = await check_postcode(ctx, text(addr.get("postcode"), 12))
        if not pc["valid"]:
            fields["postcode"] = pc["error"]
        else:
            postcode = pc["result"]["postcode"]
    if len(idempotency_key) < 12:
        raise ApiError("Something went wrong preparing your order. Please refresh and try again.", 400)
    if fields:
        raise ApiError("Please check the highlighted details.", 422, {"fields": fields})

    # Duplicate submission: return the order that already exists for this attempt.
    await _lock(ctx, f"idem:{idempotency_key}")
    existing = await ctx.session.scalar(select(Order).where(Order.idempotency_key == idempotency_key))
    if existing:
        if existing.payment_mode == "stripe" and existing.payment_status != "paid":
            from app.services import payments  # local import: payments builds on this module

            return _payment_for(existing, await payments.resume_checkout(ctx, existing))
        return _payment_for(existing)
    if stripe_client.enabled():
        from app.services import payments

        await payments.sweep_stale(ctx)  # release stock held by abandoned Checkout pages

    # Re-price everything at the moment of ordering.
    redeem = whole(body.get("redeemPoints"))
    quote = await build_quote(
        ctx,
        lines=body.get("lines"),
        postcode=None if collecting else postcode,
        fulfilment="collection" if collecting else "delivery",
        promo_code=text(body.get("promoCode"), 40) or None,
        redeem_points=redeem if redeem is not None else 0,
        customer_id=customer.id if customer else None,
        lock_promo=True,  # a code with a usage limit can't be redeemed past the limit by two orders at once
    )
    if not quote["canCheckout"]:
        raise ApiError(quote["blockers"][0] if quote["blockers"] else "Your basket can't be checked out yet.", 409, {"quote": quote})
    if num(body.get("expectedTotalPence")) != quote["totalPence"]:
        raise ApiError("Prices or delivery charges have changed since you last reviewed your order. Please review the updated total.", 409, {"quote": quote})
    # Tracked stock is taken now, in this transaction, so the last portions can't be sold twice.
    await take_stock(ctx, quote["lines"])

    chilled_date = slot_id = slot_label = None
    collection_date = collection_slot_id = collection_slot_label = None
    if collecting:
        want_day = text(body.get("collectionDate"), 10)
        want_slot = text(body.get("collectionSlotId"), 20)
        day = next((d for d in await get_collection_dates(ctx) if d["date"] == want_day), None)
        slot = next((s for s in day["slots"] if s["id"] == want_slot), None) if day else None
        if not day or not slot:
            raise ApiError("Choose a collection day and time slot.", 422)
        if not day["open"]:
            raise ApiError(f"Collection on {day['longLabel']} needs more notice, so that slot has closed. Please choose another day.", 409)
        if not slot["available"]:
            raise ApiError(f"The {slot['label']} slot on {day['longLabel']} is no longer available. Please choose another slot.", 409)
        await _lock(ctx, f"collection:{day['date']}:{slot['id']}")
        if await _fresh_count(ctx, "collection", day["date"], slot["id"]) >= config["collection"]["capacityPerSlot"]:
            raise ApiError("That collection slot has just been fully booked. Please choose another slot.", 409)
        collection_date, collection_slot_id, collection_slot_label = day["date"], slot["id"], f"{day['longLabel']}, {slot['label']}"
    elif quote["chilled"]:
        want_day = text(body.get("chilledDate"), 10)
        want_slot = text(body.get("chilledSlotId"), 20)
        day = next((d for d in await get_chilled_dates(ctx) if d["date"] == want_day), None)
        slot = next((s for s in day["slots"] if s["id"] == want_slot), None) if day else None
        if not day or not slot:
            raise ApiError("Choose a delivery day and time slot for your chilled meals.", 422)
        if not day["open"]:
            raise ApiError(f"The order cut-off for {day['longLabel']} has passed. Please choose another day.", 409)
        if not slot["available"]:
            raise ApiError(f"The {slot['label']} slot on {day['longLabel']} is now fully booked. Please choose another slot.", 409)
        await _lock(ctx, f"chilled:{day['date']}:{slot['id']}")
        if await _fresh_count(ctx, "chilled", day["date"], slot["id"]) >= config["chilledSchedule"]["capacityPerSlot"]:
            raise ApiError("That delivery slot has just been fully booked. Please choose another slot.", 409)
        chilled_date, slot_id, slot_label = day["date"], slot["id"], f"{day['longLabel']}, {slot['label']}"
    frozen = get_frozen_estimate(ctx) if quote["frozen"] and not collecting else None

    reference = await _new_reference(ctx)
    order = Order(
        reference=reference,
        idempotency_key=idempotency_key,
        customer_id=customer.id if customer else None,
        name=name,
        email=email,
        phone=phone,
        address_line1="" if collecting else line1,
        address_line2="" if collecting else line2,
        address_city="" if collecting else city,
        address_postcode="" if collecting else postcode,
        status="pending_payment",
        payment_status="unpaid",
        payment_mode="demo",
        subtotal_pence=quote["subtotalPence"],
        promo_code=quote["promo"]["code"] if quote["promo"] and quote["promo"]["valid"] else None,
        discount_pence=quote["discountPence"],
        reward_points_redeemed=quote["rewards"]["applied"],
        reward_discount_pence=quote["rewardDiscountPence"],
        chilled_delivery_pence=quote["chilled"]["deliveryPence"] if quote["chilled"] else 0,
        frozen_delivery_pence=quote["frozen"]["deliveryPence"] if quote["frozen"] else 0,
        total_pence=quote["totalPence"],
        points_earned=quote["pointsToEarn"] if customer else 0,
        chilled_date=chilled_date,
        chilled_slot_id=slot_id,
        chilled_slot_label=slot_label,
        fulfilment="collection" if collecting else "delivery",
        collection_date=collection_date,
        collection_slot_id=collection_slot_id,
        collection_slot_label=collection_slot_label,
        frozen_dispatch_date=frozen["dispatchDate"] if frozen else None,
        frozen_estimate=f"Dispatched {frozen['dispatchLabel']} · estimated delivery {frozen['estimateLabel']}" if frozen else None,
        created_at=ctx.now,
        paid_at=None,
    )
    ctx.session.add(order)
    await ctx.session.flush()
    for ln in quote["lines"]:
        ctx.session.add(
            OrderItem(
                order_id=order.id,
                kind=ln["type"],
                ref_id=ln["refId"],
                variant_id=ln["variantId"],
                name=ln["name"],
                image=ln["image"],
                range=ln["range"],
                variant_label=ln["variantLabel"],
                quantity=ln["qty"],
                unit_price_pence=ln["unitPricePence"],
                line_total_pence=ln["lineTotalPence"],
                contents=ln["contents"],
            )
        )

    if customer and not collecting and body.get("saveAddress") is True:
        mine = (await ctx.session.scalars(select(Address).where(Address.customer_id == customer.id))).all()
        same = any(a.line1.lower() == line1.lower() and a.postcode == postcode for a in mine)
        if not same and len(mine) < 10:
            ctx.session.add(Address(customer_id=customer.id, label="Address" if mine else "Home", line1=line1, line2=line2, city=city, postcode=postcode, is_default=not mine))
    await ctx.session.flush()
    if stripe_client.enabled():
        from app.services import payments

        return _payment_for(order, await payments.start_checkout(ctx, order, sum(ln["qty"] for ln in quote["lines"])))
    return _payment_for(order)


async def _new_reference(ctx: Ctx) -> str:
    while True:
        ref = f"CC-{random_code(8)}"
        if not await ctx.session.scalar(select(Order.id).where(Order.reference == ref)):
            return ref


async def _tx(ctx: Ctx, customer_id: int, order_id: int | None, kind: str, points: int, description: str, expires_at: datetime | None, at: datetime) -> RewardTransaction:
    tx = RewardTransaction(customer_id=customer_id, order_id=order_id, kind=kind, points=points, description=description, expires_at=expires_at, created_at=at)
    ctx.session.add(tx)
    await ctx.session.flush()
    if points > 0 and kind in ("earn", "referral"):
        await notifications.points_added(ctx, customer_id, tx.id, points, description, at)
    return tx


async def finalize_order(ctx: Ctx, order: Order) -> None:
    """Idempotent: awards loyalty and referral rewards exactly once, when an order becomes paid."""
    if order.payment_status == "paid":
        return
    now = ctx.now
    order.payment_status = "paid"
    order.status = "confirmed"
    order.paid_at = now
    customer_id = order.customer_id
    if not customer_id:
        return
    await notifications.order_confirmed(ctx, order)

    rewards, rules = ctx.config["rewards"], ctx.config["referral"]
    expires = add_months(now, rewards["expiryMonths"])
    if order.reward_points_redeemed > 0:
        balance = await reward_balance(ctx, customer_id)
        await _tx(ctx, customer_id, order.id, "redeem", -min(order.reward_points_redeemed, balance), f"Redeemed on order {order.reference}", None, now)
    if order.points_earned > 0:
        suffix = " (double points)" if rewards["doublePoints"]["active"] else ""
        await _tx(ctx, customer_id, order.id, "earn", order.points_earned, f"Earned on order {order.reference}{suffix}", expires, now)

    # Referral rewards are only released once the referred customer's order meets the qualifying spend.
    goods_paid = order.subtotal_pence - order.discount_pence - order.reward_discount_pence
    if goods_paid >= rules["minQualifyingOrderPence"]:
        referral = await ctx.session.scalar(select(Referral).where(Referral.referred_id == customer_id, Referral.status == "registered").with_for_update())
        if referral:
            referral.status = "qualified"
            referral.qualified_at = now
            referral.reward_points = rules["referrerPoints"]
            await _tx(ctx, referral.referrer_id, order.id, "referral", rules["referrerPoints"], "Referral reward: your friend placed a qualifying order", expires, now)
            await _tx(ctx, customer_id, order.id, "referral", rules["friendPoints"], "Welcome reward for joining through a friend", expires, now)


def validate_demo_card(body: Json, now: datetime) -> dict[str, Any]:
    """Returns {"card": digits} or {"fields": {...}}."""
    card = re.sub(r"\D", "", text(body.get("cardNumber"), 30))
    expiry = re.match(r"^(\d{2})\s*/\s*(\d{2})$", text(body.get("expiry"), 8))
    cvc = text(body.get("cvc"), 4)
    fields: dict[str, str] = {}
    if len(card) != 16:
        fields["cardNumber"] = "Enter the 16-digit card number."
    month = int(expiry.group(1)) if expiry else 0
    if not expiry or month < 1 or month > 12:
        fields["expiry"] = "Use the format MM/YY."
    else:
        year = 2000 + int(expiry.group(2))
        first_day_after = datetime(year + (1 if month == 12 else 0), month % 12 + 1, 1, tzinfo=UTC)
        if first_day_after <= now:
            fields["expiry"] = "This card has expired."
    if not re.match(r"^\d{3,4}$", cvc):
        fields["cvc"] = "Enter the 3-digit security code."
    return {"fields": fields} if fields else {"card": card}


async def settle_demo_payment(ctx: Ctx, order: Order, card: str) -> tuple[int, dict[str, Any]]:
    """Takes no money and stores no card details: Stripe's published test card numbers drive success and decline."""
    if card == "4242424242424242":
        await finalize_order(ctx, order)
        return 200, {"status": "paid", "reference": order.reference}
    if order.payment_status in ("unpaid", "failed"):
        order.payment_status = "failed"
    if card == "4000000000000002":
        return 402, {"error": "Your card was declined. You haven't been charged and your basket has been kept. Try another card.", "code": "card_declined"}
    return 402, {"error": "This preview only accepts Stripe test cards: 4242 4242 4242 4242 succeeds, 4000 0000 0000 0002 is declined.", "code": "test_card_required"}


# ---------------------------------------------------------------------- reads


async def find_order(ctx: Ctx, reference: str, for_update: bool = False) -> Order | None:
    stmt = select(Order).where(Order.reference == reference.upper())
    if for_update:
        stmt = stmt.with_for_update()
    return await ctx.session.scalar(stmt)


async def items_of(ctx: Ctx, order_ids: list[int]) -> dict[int, list[OrderItem]]:
    rows = (await ctx.session.scalars(select(OrderItem).where(OrderItem.order_id.in_(order_ids)).order_by(OrderItem.id))).all() if order_ids else []
    out: dict[int, list[OrderItem]] = {i: [] for i in order_ids}
    for r in rows:
        out[r.order_id].append(r)
    return out


def order_dto(o: Order) -> dict[str, Any]:
    return {
        "id": o.id,
        "reference": o.reference,
        "userId": o.customer_id,
        "name": o.name,
        "email": o.email,
        "phone": o.phone,
        "address": {"line1": o.address_line1, "line2": o.address_line2, "city": o.address_city, "postcode": o.address_postcode},
        "status": o.status,
        "paymentStatus": o.payment_status,
        "paymentMode": o.payment_mode,
        "subtotalPence": o.subtotal_pence,
        "promoCode": o.promo_code,
        "discountPence": o.discount_pence,
        "rewardPointsRedeemed": o.reward_points_redeemed,
        "rewardDiscountPence": o.reward_discount_pence,
        "chilledDeliveryPence": o.chilled_delivery_pence,
        "frozenDeliveryPence": o.frozen_delivery_pence,
        "totalPence": o.total_pence,
        "pointsEarned": o.points_earned,
        "chilledDate": o.chilled_date,
        "chilledSlotId": o.chilled_slot_id,
        "chilledSlotLabel": o.chilled_slot_label,
        "fulfilment": o.fulfilment,
        "collectionDate": o.collection_date,
        "collectionSlotId": o.collection_slot_id,
        "collectionSlotLabel": o.collection_slot_label,
        "frozenDispatchDate": o.frozen_dispatch_date,
        "frozenEstimate": o.frozen_estimate,
        "createdAt": iso(o.created_at),
        "paidAt": iso(o.paid_at),
    }


def item_dto(i: OrderItem) -> dict[str, Any]:
    return {
        "id": i.id,
        "orderId": i.order_id,
        "kind": i.kind,
        "refId": i.ref_id,
        "variantId": i.variant_id,
        "name": i.name,
        "image": i.image,
        "range": i.range,
        "variantLabel": i.variant_label,
        "quantity": i.quantity,
        "unitPricePence": i.unit_price_pence,
        "lineTotalPence": i.line_total_pence,
        "contents": i.contents,
    }


async def orders_for_customer(ctx: Ctx, customer_id: int) -> list[dict[str, Any]]:
    orders = (
        await ctx.session.scalars(select(Order).where(Order.customer_id == customer_id, Order.payment_status == "paid").order_by(Order.created_at.desc(), Order.id.desc()))
    ).all()
    items = await items_of(ctx, [o.id for o in orders])
    return [{"order": order_dto(o), "items": [item_dto(i) for i in items[o.id]]} for o in orders]


async def reward_summary(ctx: Ctx, customer_id: int) -> dict[str, Any]:
    history = (
        await ctx.session.scalars(
            select(RewardTransaction).where(RewardTransaction.customer_id == customer_id).order_by(RewardTransaction.created_at.desc(), RewardTransaction.id.desc())
        )
    ).all()
    expiring = sorted(h.expires_at for h in history if h.points > 0 and h.expires_at)
    referrals = (
        await ctx.session.execute(
            select(Referral, Customer.name)
            .join(Customer, Customer.id == Referral.referred_id, isouter=True)
            .where(Referral.referrer_id == customer_id)
            .order_by(Referral.created_at.desc(), Referral.id.desc())
        )
    ).all()
    return {
        "history": [
            {"id": h.id, "kind": h.kind, "points": h.points, "description": h.description, "createdAt": iso(h.created_at), "expiresAt": iso(h.expires_at)} for h in history
        ],
        "balance": await reward_balance(ctx, customer_id),
        "earned": sum(h.points for h in history if h.points > 0),
        "redeemed": sum(-h.points for h in history if h.points < 0),
        "nextExpiry": iso(expiring[0]) if expiring else None,
        "referrals": [
            {"referral": {"id": r.id, "status": r.status, "rewardPoints": r.reward_points, "createdAt": iso(r.created_at)}, "friendName": friend or ""} for r, friend in referrals
        ],
    }


async def reorder_check(ctx: Ctx, order: Order, saved_postcode: str | None) -> dict[str, Any]:
    """Revalidates a previous order against today's catalogue, prices and delivery rules."""
    products = await get_products(ctx)
    bundles = await get_bundles(ctx, products)
    product_by_id = {p["id"]: p for p in products}
    postcode = None
    if saved_postcode:
        checked = await check_postcode(ctx, saved_postcode)
        postcode = checked["result"] if checked["valid"] else None

    stamp = format(int(ctx.now.timestamp() * 1000), "x")
    items = []
    for item in (await items_of(ctx, [order.id]))[order.id]:
        line = None
        now_pence = None
        reason = None
        if item.kind == "product":
            p = product_by_id.get(item.ref_id)
            if not p or not p["available"]:
                reason = "No longer available"
            else:
                variant = next((v for v in p["variants"] if v["id"] == item.variant_id), None) or p["variants"][0]
                now_pence = variant["pricePence"]
                line = {"key": f"p:{p['id']}:{variant['id']}", "type": "product", "productId": p["id"], "variantId": variant["id"], "qty": min(item.quantity, p["maxPerOrder"])}
        else:
            b = next((x for x in bundles if x["id"] == item.ref_id), None)
            contents = item.contents or []
            all_there = all((product_by_id.get(c["productId"]) or {}).get("available") for c in contents)
            if not b:
                reason = "This bundle is no longer offered"
            elif not all_there:
                reason = "A dish in this bundle is no longer available"
            else:
                cfg = b.get("config")
                if cfg:
                    selectable = [c for c in contents if not c.get("included") and not c.get("addon")]
                    addon_entries = [c for c in contents if c.get("addon")]
                    addon_by_title = {a["title"]: a for a in cfg.get("addons") or []}
                    rebuilt_addons: list[dict[str, Any]] = []
                    addon_extra = 0
                    grouped_addons: dict[str, list[dict[str, int]]] = {}
                    for ae in addon_entries:
                        adef = addon_by_title.get(ae["addon"])
                        if adef:
                            grouped_addons.setdefault(adef["id"], []).append({"productId": ae["productId"], "qty": ae["qty"]})
                    for aid, aitems in grouped_addons.items():
                        adef = next((a for a in cfg.get("addons") or [] if a["id"] == aid), None)
                        if adef:
                            addon_extra += int(adef["pricePence"])
                            rebuilt_addons.append({"addonId": aid, "items": aitems})
                    upgrade_extra = sum(int(c.get("surchargePence", 0)) * int(c["qty"]) for c in selectable)
                    now_pence = b["pricePence"] + upgrade_extra + addon_extra
                    line = {
                        "key": f"b:{b['id']}:{stamp}{item.id}",
                        "type": "bundle",
                        "bundleId": b["id"],
                        "selections": [{"productId": c["productId"], "qty": c["qty"]} for c in selectable],
                        **({"addons": rebuilt_addons} if rebuilt_addons else {}),
                        "qty": min(item.quantity, 6),
                    }
                else:
                    now_pence = b["pricePence"]
                    line = {
                        "key": f"b:{b['id']}:{stamp}{item.id}",
                        "type": "bundle",
                        "bundleId": b["id"],
                        "selections": [{"productId": c["productId"], "qty": c["qty"]} for c in contents],
                        "qty": min(item.quantity, 6),
                    }
        status = "available" if line else "unavailable"
        if line and item.range == "chilled":
            if not postcode:
                status, reason = "chilled-unchecked", "Check your postcode to confirm chilled delivery"
            elif not postcode["chilled"]:
                status, reason = "not-deliverable", f"Chilled delivery isn't available for {postcode['postcode']}"
        elif line and postcode and not postcode["frozen"]:
            status, reason = "not-deliverable", f"Frozen delivery isn't available for {postcode['postcode']}"
        items.append(
            {
                "name": item.name,
                "range": item.range,
                "qty": item.quantity,
                "wasPence": item.unit_price_pence,
                "nowPence": now_pence,
                "status": status,
                "reason": reason,
                "line": line if status == "available" else None,
            }
        )
    return {"reference": order.reference, "postcode": postcode, "items": items}


async def paid_order_count(ctx: Ctx) -> int:
    return int(await ctx.session.scalar(select(func.count()).select_from(Order).where(Order.payment_status == "paid")) or 0)
