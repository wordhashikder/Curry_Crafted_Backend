"""Basket quote: the single source of truth for pricing and eligibility.

The browser only ever sends product ids and quantities; names, prices, availability, delivery rules,
discounts and totals are all resolved here.
"""

from typing import Any

from app.core.context import Ctx
from app.models import PromoCode
from app.services.catalog import DESSERT_CATEGORY, DRINK_CATEGORY, MAIN_CATEGORIES, all_bundle_rows, all_product_rows, check_postcode, get_bundles, get_products
from app.services.rewards import reward_balance
from app.utils.coerce import count, format_price, is_object, text, whole


async def build_quote(
    ctx: Ctx,
    *,
    lines: Any,
    postcode: str | None = None,
    promo_code: str | None = None,
    redeem_points: int | None = 0,
    customer_id: int | None = None,
    fulfilment: Any = None,
) -> dict[str, Any]:
    config = ctx.config
    # Click & Collect is an explicit, whitelisted mode: anything else is a normal delivery quote.
    mode = "collection" if fulfilment == "collection" else "delivery"
    collecting = mode == "collection"
    products = await get_products(ctx)
    bundles = await get_bundles(ctx, products)
    pc: dict[str, Any] | None = None
    if postcode and not collecting:
        checked = await check_postcode(ctx, postcode)
        pc = checked["result"] if checked["valid"] else None
    product_by_id = {p["id"]: p for p in products}
    bundle_by_id = {b["id"]: b for b in bundles}
    product_rows = await all_product_rows(ctx)
    bundle_rows = await all_bundle_rows(ctx)

    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in (lines if isinstance(lines, list) else [])[:60]:
        if not is_object(raw):
            continue
        key = raw.get("key")
        if not isinstance(key, str) or key in seen:
            continue
        wanted = whole(raw.get("qty"))
        if wanted is None or wanted < 1:
            continue
        seen.add(key)
        kind = raw.get("type")

        gone = {
            "key": key,
            "type": "bundle" if kind == "bundle" else "product",
            "refId": 0,
            "slug": None,
            "name": "Item no longer available",
            "image": "",
            "range": "frozen",
            "variantId": None,
            "variantLabel": None,
            "qty": wanted,
            "maxQty": wanted,
            "unitPricePence": 0,
            "lineTotalPence": 0,
            "purchasable": False,
            "eligible": False,
            "issue": "This item has been removed from our menu.",
            "contents": None,
        }

        def frozen_off(type_: str, id_: int | None, gone: dict[str, Any] = gone) -> dict[str, Any] | None:
            """A frozen item left in a basket while the Frozen range is switched off: named, but can't be bought."""
            if ctx.frozen_enabled or id_ is None:
                return None
            pool = product_rows if type_ == "product" else bundle_rows
            rec = next((x for x in pool if x.id == id_ and x.active), None)
            if not rec or rec.range != "frozen":
                return None
            return {**gone, "refId": rec.id, "name": rec.name, "image": rec.image, "issue": "Our frozen range isn't available right now. Remove this item to continue."}

        if kind == "product":
            pid = whole(raw.get("productId"))
            p = product_by_id.get(pid if pid is not None else -1)
            if not p:
                out.append(frozen_off(kind, pid) or gone)
                continue
            variant = next((v for v in p["variants"] if v["id"] == raw.get("variantId")), None) or (p["variants"][0] if p["variants"] else None)
            qty = min(wanted, p["maxPerOrder"])
            price = variant["pricePence"] if variant else 0
            issue = None
            if not p["available"]:
                issue = "Currently unavailable. Remove this item to continue."
            elif wanted > p["maxPerOrder"]:
                issue = f"Limited to {p['maxPerOrder']} per order."
            out.append(
                {
                    "key": key,
                    "type": "product",
                    "refId": p["id"],
                    "slug": p["slug"],
                    "name": p["name"],
                    "image": p["image"],
                    "range": p["range"],
                    "variantId": variant["id"] if variant else None,
                    "variantLabel": variant["label"] if variant else None,
                    "qty": qty,
                    "maxQty": p["maxPerOrder"],
                    "unitPricePence": price,
                    "lineTotalPence": price * qty,
                    "purchasable": p["available"],
                    "eligible": True,
                    "issue": issue,
                    "contents": None,
                }
            )
        elif kind == "bundle":
            bid = whole(raw.get("bundleId"))
            b = bundle_by_id.get(bid if bid is not None else -1)
            if not b:
                out.append(frozen_off(kind, bid) or gone)
                continue
            mains = sides = 0
            problem = None
            contents = []
            selections = raw.get("selections")
            for sel in selections if isinstance(selections, list) else []:
                if not is_object(sel):
                    continue
                sel_qty = whole(sel.get("qty"))
                if sel_qty is None or sel_qty <= 0:
                    continue
                spid = whole(sel.get("productId"))
                product = product_by_id.get(spid if spid is not None else -1)
                if not product or not product["available"] or product["category"] in (DESSERT_CATEGORY, DRINK_CATEGORY):
                    problem = "A dish in this bundle is no longer available. Rebuild the bundle to continue."
                    continue
                # Bundles are never mixed-range: chilled and frozen are fulfilled separately.
                if product["range"] != b["range"]:
                    problem = f"This is a {b['range']} bundle and can only contain {b['range']} dishes."
                    continue
                if product["category"] in MAIN_CATEGORIES:
                    mains += sel_qty
                else:
                    sides += sel_qty
                contents.append({"productId": product["id"], "name": product["name"], "qty": sel_qty})
            if not problem and (mains != b["mainsCount"] or sides != b["sidesCount"]):
                problem = f"This bundle needs exactly {count(b['mainsCount'], 'main')} and {count(b['sidesCount'], 'side')}."
            qty = min(wanted, 6)
            out.append(
                {
                    "key": key,
                    "type": "bundle",
                    "refId": b["id"],
                    "slug": b["slug"],
                    "name": b["name"],
                    "image": b["image"],
                    "range": b["range"],
                    "variantId": None,
                    "variantLabel": f"{count(b['mainsCount'], 'main')} + {count(b['sidesCount'], 'side')}",
                    "qty": qty,
                    "maxQty": 6,
                    "unitPricePence": b["pricePence"],
                    "lineTotalPence": b["pricePence"] * qty,
                    "purchasable": not problem,
                    "eligible": True,
                    "issue": problem,
                    "contents": contents,
                }
            )

    # Delivery eligibility is validated independently for each range. Collection has no postcode rules.
    for line in out:
        if not line["purchasable"] or collecting:
            continue
        if line["range"] == "chilled":
            if not pc:
                line["eligible"] = False
                line["issue"] = line["issue"] or "Check your postcode to confirm chilled delivery."
            elif not pc["chilled"]:
                line["eligible"] = False
                line["issue"] = line["issue"] or f"Chilled delivery isn't available for {pc['postcode']}."
        elif pc and not pc["frozen"]:
            line["eligible"] = False
            line["issue"] = line["issue"] or pc["frozenNote"] or f"Frozen delivery isn't available for {pc['postcode']}."

    def group(range_: str) -> dict[str, Any] | None:
        mine = [ln for ln in out if ln["range"] == range_ and ln["purchasable"]]
        if not mine:
            return None
        rules = config["delivery"][range_]
        subtotal = sum(ln["lineTotalPence"] for ln in mine)
        item_count = sum(ln["qty"] for ln in mine)
        if collecting:
            # Collected from the kitchen: no postcode check, no delivery charge, and no per-range minimum.
            return {
                "range": range_,
                "itemCount": item_count,
                "subtotalPence": subtotal,
                "deliveryPence": 0,
                "surchargePence": 0,
                "minOrderPence": 0,
                "remainingToMinPence": 0,
                "freeOverPence": None,
                "remainingToFreePence": None,
                "status": "ok",
                "message": "Ready to collect from our kitchen. You'll choose a collection day and time at checkout.",
            }
        if range_ == "chilled":
            status = "unchecked" if not pc else "ok" if pc["chilled"] else "ineligible"
        else:
            status = "ineligible" if pc and not pc["frozen"] else "ok"
        surcharge = pc["frozenSurchargePence"] if range_ == "frozen" and pc and pc["frozen"] else 0
        free = rules["freeOverPence"] is not None and subtotal >= rules["freeOverPence"]
        delivery = 0 if status == "ineligible" else (0 if free else rules["chargePence"]) + surcharge
        if range_ == "chilled":
            if status == "ok":
                message = f"Chilled delivery is available for {pc['postcode']}. You'll choose a delivery day and time slot at checkout."  # type: ignore[index]
            elif status == "unchecked":
                message = "Chilled meals are delivered to selected postcodes only. Check your postcode to continue."
            elif ctx.frozen_enabled:
                message = f"Sorry, we don't deliver chilled meals to {pc['postcode']}. Remove these items or try our frozen range, delivered UK-wide."  # type: ignore[index]
            else:
                message = f"Sorry, we don't deliver chilled meals to {pc['postcode']}. Remove these items to continue."  # type: ignore[index]
        elif status == "ineligible":
            message = pc["frozenNote"] or f"Frozen delivery isn't available for {pc['postcode']}."  # type: ignore[index]
        elif pc:
            extra = f" {pc['frozenNote'] or ''} (+{format_price(surcharge)})" if surcharge else ""
            message = f"Frozen delivery is available for {pc['postcode']} by tracked courier.{extra}"
        else:
            message = "Frozen meals are delivered UK-wide by tracked courier. Some remote postcodes carry a surcharge, confirmed at checkout."
        return {
            "range": range_,
            "itemCount": item_count,
            "subtotalPence": subtotal,
            "deliveryPence": delivery,
            "surchargePence": surcharge,
            "minOrderPence": rules["minOrderPence"],
            "remainingToMinPence": max(0, rules["minOrderPence"] - subtotal),
            "freeOverPence": rules["freeOverPence"],
            "remainingToFreePence": None if rules["freeOverPence"] is None else max(0, rules["freeOverPence"] - subtotal),
            "status": status,
            "message": message.strip(),
        }

    chilled = group("chilled")
    frozen = group("frozen")
    subtotal = sum(ln["lineTotalPence"] for ln in out if ln["purchasable"])

    # Promotional code
    promo = None
    code = text(promo_code or "", 40).upper()
    if code:
        row = await ctx.session.get(PromoCode, code)
        if not row or not row.active:
            promo = {"code": code, "valid": False, "message": "That code isn't recognised.", "discountPence": 0}
        elif subtotal < row.min_spend_pence:
            promo = {"code": code, "valid": False, "message": f"Spend {format_price(row.min_spend_pence)} or more to use {code}.", "discountPence": 0}
        else:
            # Percentages round half-up to the nearest penny.
            discount_pence = (subtotal * row.value + 50) // 100 if row.kind == "percent" else min(row.value, subtotal)
            promo = {"code": code, "valid": True, "message": row.description or "Code applied.", "discountPence": discount_pence}
    discount = promo["discountPence"] if promo and promo["valid"] else 0

    # Reward redemption, validated against the live balance. At least £1 of goods stays payable by card.
    r = config["rewards"]
    balance = await reward_balance(ctx, customer_id) if customer_id else 0
    max_redeemable = min(balance, max(0, subtotal - discount - 100) // r["pointValuePence"])
    if max_redeemable < r["minRedeemPoints"]:
        max_redeemable = 0
    applied = min(max(0, redeem_points or 0), max_redeemable)
    if applied < r["minRedeemPoints"]:
        applied = 0
    reward_discount = applied * r["pointValuePence"]

    delivery = (chilled["deliveryPence"] if chilled else 0) + (frozen["deliveryPence"] if frozen else 0)
    total = subtotal - discount - reward_discount + delivery
    points_to_earn = ((subtotal - discount - reward_discount) // 100) * r["pointsPerPound"] * (2 if r["doublePoints"]["active"] else 1)

    blockers: list[str] = []
    if not out:
        blockers.append("Your basket is empty.")
    if any(not ln["purchasable"] for ln in out):
        blockers.append("Remove unavailable items to continue.")
    if collecting:
        c = config["collection"]
        if not c["enabled"]:
            blockers.append("Click & Collect isn't available right now. Please choose delivery instead.")
        elif subtotal < c["minOrderPence"]:
            blockers.append(f"Add {format_price(c['minOrderPence'] - subtotal)} more to reach the {format_price(c['minOrderPence'])} Click & Collect minimum.")
    for g in [] if collecting else [chilled, frozen]:
        if not g:
            continue
        if g["status"] == "unchecked":
            blockers.append("Check your postcode to confirm chilled delivery.")
        elif g["status"] == "ineligible":
            blockers.append(f"Remove {g['range']} items: {g['range']} delivery isn't available for {pc['postcode'] if pc else 'your postcode'}.")
        elif g["remainingToMinPence"] > 0:
            blockers.append(f"Add {format_price(g['remainingToMinPence'])} more from the {g['range']} range to reach the {format_price(g['minOrderPence'])} {g['range']} minimum.")

    return {
        "fulfilment": mode,
        "lines": out,
        "chilled": chilled,
        "frozen": frozen,
        "postcode": pc,
        "promo": promo,
        "rewards": {
            "signedIn": bool(customer_id),
            "balance": balance,
            "maxRedeemable": max_redeemable,
            "applied": applied,
            "discountPence": reward_discount,
            "pointValuePence": r["pointValuePence"],
            "minRedeemPoints": r["minRedeemPoints"],
        },
        "subtotalPence": subtotal,
        "discountPence": discount,
        "rewardDiscountPence": reward_discount,
        "deliveryPence": delivery,
        "totalPence": total,
        "pointsToEarn": points_to_earn,
        "blockers": blockers,
        "canCheckout": not blockers,
    }
