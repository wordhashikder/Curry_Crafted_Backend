"""Storefront API: ported from the original src/server tests, plus checkout, loyalty and Frozen range coverage."""

import uuid
from datetime import UTC, datetime

import pytest

from app.services.settings import SiteSettings, override_site_settings
from app.utils import dates
from tests.helpers import Browser, app_client

CUSTOMER = {"name": "Test Customer", "email": "test@example.test", "phone": "07700 900456"}


@pytest.fixture
async def client():
    async with app_client() as c:
        yield c


@pytest.fixture(autouse=True)
def frozen_on():
    override_site_settings(SiteSettings(frozen_range_enabled=True))
    yield
    override_site_settings(None)


def key() -> str:
    return uuid.uuid4().hex


def line(p: dict, qty: int) -> dict:
    return {"key": f"p{p['id']}:{p['variants'][0]['id']}", "type": "product", "productId": p["id"], "variantId": p["variants"][0]["id"], "qty": qty}


async def products(b: Browser) -> list[dict]:
    return (await b.call("GET", "/api/catalog/products")).json()["products"]


async def first_bookable(b: Browser, skip: int = 0) -> dict:
    days = (await b.call("GET", "/api/schedule")).json()["schedule"]["collection"]
    slots = [{"date": d["date"], "slotId": s["id"]} for d in days for s in d["slots"] if s["available"]]
    return slots[skip]


async def test_health_and_catalogue(client):
    b = Browser(client)
    assert (await b.call("GET", "/api/health")).status_code == 200
    all_products = await products(b)
    assert len(all_products) > 10
    assert all(p["pricePence"] > 0 and p["variants"] for p in all_products)
    assert (await b.call("GET", "/api/nope")).status_code == 404


async def test_postcodes(client):
    b = Browser(client)
    r = await b.call("POST", "/api/postcode", {"postcode": "dy9 8du"})
    assert r.status_code == 200 and r.json()["result"]["chilled"] is True and "cc_postcode" in b.jar
    r = await b.call("POST", "/api/postcode", {"postcode": "SW1A 1AA"})
    assert r.json()["result"]["chilled"] is False and r.json()["result"]["frozen"] is True
    assert (await b.call("POST", "/api/postcode", {"postcode": "nope"})).status_code == 422


async def test_quote_ignores_client_prices_and_enforces_minimum(client):
    b = Browser(client)
    chilled = next(p for p in await products(b) if p["range"] in ("chilled", "both") and p["available"])
    q = (await b.call("POST", "/api/cart/quote", {"lines": [{**line(chilled, 1), "unitPricePence": 1}], "postcode": "DY9 8DU"})).json()["quote"]
    assert q["subtotalPence"] == chilled["variants"][0]["pricePence"]
    assert q["canCheckout"] is False
    qty = -(-2000 // chilled["variants"][0]["pricePence"])
    assert (await b.call("POST", "/api/cart/quote", {"lines": [line(chilled, qty)], "postcode": "DY9 8DU"})).json()["quote"]["canCheckout"] is True


async def test_demo_login_and_private_account_data(client):
    b = Browser(client)
    r = await b.call("POST", "/api/auth/login", {"email": "Demo@CurryCrafted.test", "password": "Curry1234!"})
    assert r.status_code == 200 and "cc_session" in b.jar
    assert (await b.call("GET", "/api/account/orders")).status_code == 200
    wrong = await Browser(client).call("POST", "/api/auth/login", {"email": "demo@currycrafted.test", "password": "nope"})
    unknown = await Browser(client).call("POST", "/api/auth/login", {"email": "who@currycrafted.test", "password": "nope"})
    assert wrong.status_code == unknown.status_code == 401 and wrong.json() == unknown.json()
    assert (await Browser(client).call("GET", "/api/account/orders")).status_code == 401


async def test_register_checkout_pay_earns_points_and_notifies(client):
    b = Browser(client)
    email = f"new-{key()[:8]}@example.test"
    r = await b.call(
        "POST",
        "/api/auth/register",
        {"name": "New Person", "email": email, "phone": "07700 900789", "password": "longenough1", "confirmPassword": "longenough1", "referralCode": "DEMO-CURRY"},
    )
    assert r.status_code == 200
    chilled = next(p for p in await products(b) if p["range"] in ("chilled", "both") and p["available"])
    lines = [line(chilled, 4)]
    quote = (await b.call("POST", "/api/cart/quote", {"lines": lines, "postcode": "DY8 1AB"})).json()["quote"]
    day = next(d for d in (await b.call("GET", "/api/schedule")).json()["schedule"]["chilled"] if d["open"])
    body = {
        "idempotencyKey": key(),
        "customer": {**CUSTOMER, "email": email},
        "address": {"line1": "1 High Street", "city": "Stourbridge", "postcode": "DY8 1AB"},
        "lines": lines,
        "expectedTotalPence": quote["totalPence"],
        "chilledDate": day["date"],
        "chilledSlotId": day["slots"][0]["id"],
        "saveAddress": True,
    }
    placed = await b.call("POST", "/api/checkout", body)
    assert placed.status_code == 200, placed.json()
    ref = placed.json()["reference"]
    # The same attempt again returns the same order.
    assert (await b.call("POST", "/api/checkout", body)).json()["reference"] == ref
    declined = await b.call("POST", "/api/checkout/pay", {"reference": ref, "cardNumber": "4000 0000 0000 0002", "expiry": "12/34", "cvc": "123"})
    assert declined.status_code == 402 and declined.json()["code"] == "card_declined"
    paid = await b.call("POST", "/api/checkout/pay", {"reference": ref, "cardNumber": "4242 4242 4242 4242", "expiry": "12/34", "cvc": "123"})
    assert paid.status_code == 200 and paid.json()["status"] == "paid"
    again = await b.call("POST", "/api/checkout/pay", {"reference": ref, "cardNumber": "4242 4242 4242 4242", "expiry": "12/34", "cvc": "123"})
    assert again.json() == {"status": "paid", "reference": ref}

    rewards = (await b.call("GET", "/api/account/rewards")).json()
    assert rewards["balance"] == quote["pointsToEarn"] + 100  # order points + referral welcome reward
    assert [o["order"]["reference"] for o in (await b.call("GET", "/api/account/orders")).json()["orders"]] == [ref]
    assert len((await b.call("GET", "/api/account/addresses")).json()["addresses"]) == 1
    notes = (await b.call("GET", "/api/account/notifications")).json()
    titles = [n["title"] for n in notes["notifications"]]
    assert f"Order {ref} confirmed" in titles and notes["unread"] == len(titles)


async def test_collection_order_without_address_keeps_postcode(client):
    b = Browser(client)
    all_products = await products(b)
    chilled = next(p for p in all_products if p["range"] in ("chilled", "both") and p["available"])
    frozen = next(p for p in all_products if p["id"] != chilled["id"] and p["range"] in ("frozen", "both") and p["available"])
    slot = await first_bookable(b)
    lines = [line(chilled, 1), line(frozen, 1)]
    quote = (await b.call("POST", "/api/cart/quote", {"lines": lines, "fulfilment": "collection"})).json()["quote"]
    placed = await b.call(
        "POST",
        "/api/checkout",
        {
            "idempotencyKey": key(),
            "customer": CUSTOMER,
            "fulfilment": "collection",
            "lines": lines,
            "collectionDate": slot["date"],
            "collectionSlotId": slot["slotId"],
            "expectedTotalPence": quote["totalPence"],
        },
    )
    assert placed.status_code == 200
    assert "cc_postcode" not in placed.headers.get("set-cookie", "")
    ref = placed.json()["reference"]
    assert (await b.call("POST", "/api/checkout/pay", {"reference": ref, "cardNumber": "4242424242424242", "expiry": "12/34", "cvc": "123"})).status_code == 200
    order = (await b.call("GET", f"/api/orders/{ref}")).json()["order"]
    assert order["fulfilment"] == "collection" and order["chilledDate"] is None and order["paymentStatus"] == "paid"
    assert order["address"]["line1"] == "" and order["chilledDeliveryPence"] == 0
    # Someone else's browser can't see it.
    assert (await Browser(client).call("GET", f"/api/orders/{ref}")).status_code == 403


async def test_collection_slot_capacity(client):
    b = Browser(client)
    chilled = next(p for p in await products(b) if p["range"] in ("chilled", "both") and p["available"])
    lines = [line(chilled, 1)]
    total = (await b.call("POST", "/api/cart/quote", {"lines": lines, "fulfilment": "collection"})).json()["quote"]["totalPence"]
    slot = await first_bookable(b, 3)
    body = {"customer": CUSTOMER, "fulfilment": "collection", "lines": lines, "collectionDate": slot["date"], "collectionSlotId": slot["slotId"], "expectedTotalPence": total}
    for _ in range(12):
        assert (await b.call("POST", "/api/checkout", {**body, "idempotencyKey": key()})).status_code == 200
    over = await b.call("POST", "/api/checkout", {**body, "idempotencyKey": key()})
    assert over.status_code == 409 and "slot" in over.json()["error"].lower()


async def test_collection_lead_time(client, monkeypatch):
    monkeypatch.setattr(dates, "utcnow", lambda: datetime(2026, 12, 1, 9, 0, tzinfo=UTC))  # Tuesday 9am London
    b = Browser(client)
    days = (await b.call("GET", "/api/schedule")).json()["schedule"]["collection"]
    tue = next(d for d in days if d["date"] == "2026-12-01")
    wed = next(d for d in days if d["date"] == "2026-12-02")
    assert tue["open"] is False and not any(s["available"] for s in tue["slots"])
    assert [s["available"] for s in wed["slots"]] == [True, True, True]


async def test_delivery_orders_need_an_address(client):
    b = Browser(client)
    chilled = next(p for p in await products(b) if p["range"] in ("chilled", "both") and p["available"])
    r = await b.call(
        "POST", "/api/checkout", {"lines": [line(chilled, 5)], "customer": CUSTOMER, "idempotencyKey": key(), "address": {"line1": "", "line2": "", "city": "", "postcode": ""}}
    )
    assert r.status_code == 422 and {"line1", "postcode"} <= set(r.json()["fields"])


async def test_frozen_range_off_hides_and_blocks_frozen(client):
    from sqlalchemy import update

    from app.core.database import session_factory
    from app.models import Product

    b = Browser(client)
    target = (await products(b))[0]
    # Temporarily set one product to frozen-only to verify Frozen-off hiding & blocking while 'both' stays live.
    async with session_factory()() as s:
        await s.execute(update(Product).where(Product.id == target["id"]).values(range="frozen"))
        await s.commit()
    try:
        override_site_settings(SiteSettings(frozen_range_enabled=False))
        listed = await products(b)
        assert all(p["range"] in ("chilled", "both") for p in listed)
        assert all(p["id"] != target["id"] for p in listed)
        assert all(x["range"] == "chilled" for x in (await b.call("GET", "/api/catalog/bundles")).json()["bundles"])
        assert (await b.call("GET", "/api/delivery/restrictions")).json()["restrictions"] == []
        q = (await b.call("POST", "/api/cart/quote", {"lines": [line(target, 4)], "postcode": "SW1A 1AA"})).json()["quote"]
        assert q["canCheckout"] is False and "frozen range" in q["lines"][0]["issue"]
        assert (await b.call("GET", "/api/settings")).json() == {"settings": {"frozenRangeEnabled": False}}
    finally:
        async with session_factory()() as s:
            await s.execute(update(Product).where(Product.id == target["id"]).values(range="both"))
            await s.commit()


async def test_meal_bundle_4step_pricing_and_lamb_supplements(client):
    b = Browser(client)
    bundles = (await b.call("GET", "/api/catalog/bundles")).json()["bundles"]
    solo = next(x for x in bundles if x["slug"] == "solo-supper")
    duo = next(x for x in bundles if x["slug"] == "dinner-for-two")

    # Verify 4 selectable steps (curries, rice, naan, desserts) & option pricePence present
    assert [s["id"] for s in solo["config"]["steps"]] == ["curries", "rice", "naan", "desserts"]
    assert solo["config"]["fixedItems"] == []
    assert all(opt["pricePence"] > 0 for st in solo["config"]["steps"] for opt in st["options"])

    curry_step, rice_step, naan_step, dessert_step = solo["config"]["steps"]
    chicken_opt = next(o for o in curry_step["options"] if o["surchargePence"] == 0)
    lamb_opt = next(o for o in curry_step["options"] if o["surchargePence"] == 199)
    rice_opt = rice_step["options"][0]
    naan_opt = naan_step["options"][0]
    cookie_opt = next(o for o in dessert_step["options"] if o["slug"] == "cookie-dough")
    ice_cream_addon = next(a for a in solo["config"]["addons"] if a["id"] == "ice-cream")

    # 1. Single meal deal (£9.99) with Chicken + Rice + Naan + Cookie Dough
    q_base = (
        await b.call(
            "POST",
            "/api/cart/quote",
            {
                "postcode": "DY9 8DU",
                "lines": [
                    {
                        "key": "b:solo:1",
                        "type": "bundle",
                        "bundleId": solo["id"],
                        "qty": 1,
                        "selections": [
                            {"productId": chicken_opt["productId"], "qty": 1, "stepId": "curries"},
                            {"productId": rice_opt["productId"], "qty": 1, "stepId": "rice"},
                            {"productId": naan_opt["productId"], "qty": 1, "stepId": "naan"},
                            {"productId": cookie_opt["productId"], "qty": 1, "stepId": "desserts"},
                        ],
                    }
                ],
            },
        )
    ).json()["quote"]
    ln_base = q_base["lines"][0]
    assert ln_base["purchasable"] is True
    assert ln_base["basePricePence"] == 999
    assert ln_base["upgradePence"] == 0
    assert ln_base["unitPricePence"] == 999

    # 2. Single meal deal with 1 Lamb (+£1.99) + Add Ice Cream (+£1.50) = £13.48
    q_lamb = (
        await b.call(
            "POST",
            "/api/cart/quote",
            {
                "postcode": "DY9 8DU",
                "lines": [
                    {
                        "key": "b:solo:2",
                        "type": "bundle",
                        "bundleId": solo["id"],
                        "qty": 1,
                        "selections": [
                            {"productId": lamb_opt["productId"], "qty": 1, "stepId": "curries"},
                            {"productId": rice_opt["productId"], "qty": 1, "stepId": "rice"},
                            {"productId": naan_opt["productId"], "qty": 1, "stepId": "naan"},
                            {"productId": cookie_opt["productId"], "qty": 1, "stepId": "desserts"},
                        ],
                        "addons": [{"addonId": "ice-cream", "items": [{"productId": ice_cream_addon["options"][0]["productId"], "qty": 1}]}],
                    }
                ],
            },
        )
    ).json()["quote"]
    ln_lamb = q_lamb["lines"][0]
    assert ln_lamb["purchasable"] is True
    assert ln_lamb["basePricePence"] == 999
    assert ln_lamb["upgradePence"] == 199
    assert ln_lamb["addonPence"] == 150
    assert ln_lamb["unitPricePence"] == 1348

    # 3. 2-Person bundle (£19.99) with 2 Lamb curries (+£3.98) = £23.97
    q_duo = (
        await b.call(
            "POST",
            "/api/cart/quote",
            {
                "postcode": "DY9 8DU",
                "lines": [
                    {
                        "key": "b:duo:1",
                        "type": "bundle",
                        "bundleId": duo["id"],
                        "qty": 1,
                        "selections": [
                            {"productId": lamb_opt["productId"], "qty": 2, "stepId": "curries"},
                            {"productId": rice_opt["productId"], "qty": 2, "stepId": "rice"},
                            {"productId": naan_opt["productId"], "qty": 1, "stepId": "naan"},
                            {"productId": cookie_opt["productId"], "qty": 2, "stepId": "desserts"},
                        ],
                    }
                ],
            },
        )
    ).json()["quote"]
    ln_duo = q_duo["lines"][0]
    assert ln_duo["purchasable"] is True
    assert ln_duo["basePricePence"] == 1999
    assert ln_duo["upgradePence"] == 398
    assert ln_duo["unitPricePence"] == 2397

    # 4. Missing rice selection fails validation
    q_bad = (
        await b.call(
            "POST",
            "/api/cart/quote",
            {
                "postcode": "DY9 8DU",
                "lines": [
                    {
                        "key": "b:solo:bad",
                        "type": "bundle",
                        "bundleId": solo["id"],
                        "qty": 1,
                        "selections": [
                            {"productId": chicken_opt["productId"], "qty": 1, "stepId": "curries"},
                            {"productId": naan_opt["productId"], "qty": 1, "stepId": "naan"},
                            {"productId": cookie_opt["productId"], "qty": 1, "stepId": "desserts"},
                        ],
                    }
                ],
            },
        )
    ).json()["quote"]
    assert q_bad["lines"][0]["purchasable"] is False
    assert "Rice" in q_bad["lines"][0]["issue"]


async def test_phase5_delivery_rules_cutoff_tiers_and_validation(client, monkeypatch):
    b = Browser(client)
    butter = next(p for p in await products(b) if p["slug"] == "butter-chicken")
    assert butter["pricePence"] == 679

    # 1. Friday & Saturday only + 8:00 PM previous-day cut-off boundaries
    # 2026-12-10 is Thursday, 2026-12-11 is Friday, 2026-12-12 is Saturday (London = UTC in December).
    monkeypatch.setattr(dates, "utcnow", lambda: datetime(2026, 12, 10, 19, 59, tzinfo=UTC))
    chilled_1959 = (await b.call("GET", "/api/schedule")).json()["schedule"]["chilled"]
    assert chilled_1959 and all(d["weekday"] in ("Fri", "Sat") for d in chilled_1959)
    assert next(d for d in chilled_1959 if d["date"] == "2026-12-11")["open"] is True
    assert next(d for d in chilled_1959 if d["date"] == "2026-12-12")["open"] is True

    monkeypatch.setattr(dates, "utcnow", lambda: datetime(2026, 12, 10, 20, 0, tzinfo=UTC))
    chilled_2000 = (await b.call("GET", "/api/schedule")).json()["schedule"]["chilled"]
    assert next(d for d in chilled_2000 if d["date"] == "2026-12-11")["open"] is False
    assert next(d for d in chilled_2000 if d["date"] == "2026-12-12")["open"] is True

    monkeypatch.setattr(dates, "utcnow", lambda: datetime(2026, 12, 11, 19, 59, tzinfo=UTC))
    chilled_fri_1959 = (await b.call("GET", "/api/schedule")).json()["schedule"]["chilled"]
    assert next(d for d in chilled_fri_1959 if d["date"] == "2026-12-11")["open"] is False
    assert next(d for d in chilled_fri_1959 if d["date"] == "2026-12-12")["open"] is True

    monkeypatch.setattr(dates, "utcnow", lambda: datetime(2026, 12, 11, 20, 0, tzinfo=UTC))
    chilled_fri_2000 = (await b.call("GET", "/api/schedule")).json()["schedule"]["chilled"]
    assert next(d for d in chilled_fri_2000 if d["date"] == "2026-12-12")["open"] is False

    # 2. Order value tiers: < £20, £20–£29.99 (£4 fee), >= £30 (Free), and Click & Collect (£0 fee, no £20 min)
    q_under = (await b.call("POST", "/api/cart/quote", {"lines": [line(butter, 2)], "postcode": "DY9 8DU"})).json()["quote"]
    assert q_under["subtotalPence"] == 1358 and q_under["canCheckout"] is False
    assert q_under["chilled"]["minOrderPence"] == 2000 and q_under["chilled"]["remainingToMinPence"] == 642

    # Same basket switched to Click & Collect: preserved items, £0 delivery, checkout allowed
    q_collect = (await b.call("POST", "/api/cart/quote", {"lines": [line(butter, 2)], "fulfilment": "collection"})).json()["quote"]
    assert q_collect["subtotalPence"] == 1358 and q_collect["deliveryPence"] == 0 and q_collect["canCheckout"] is True

    # £20.37 (3 × £6.79): between £20 and £29.99 -> £4.00 delivery fee
    q_mid = (await b.call("POST", "/api/cart/quote", {"lines": [line(butter, 3)], "postcode": "DY9 8DU"})).json()["quote"]
    assert q_mid["subtotalPence"] == 2037 and q_mid["deliveryPence"] == 400 and q_mid["totalPence"] == 2437
    assert q_mid["chilled"]["freeOverPence"] == 3000 and q_mid["chilled"]["remainingToFreePence"] == 963
    assert q_mid["canCheckout"] is True

    # £33.95 (5 × £6.79): >= £30.00 -> Free delivery (£0)
    q_free = (await b.call("POST", "/api/cart/quote", {"lines": [line(butter, 5)], "postcode": "DY9 8DU"})).json()["quote"]
    assert q_free["subtotalPence"] == 3395 and q_free["deliveryPence"] == 0 and q_free["totalPence"] == 3395
    assert q_free["canCheckout"] is True

    # 3. Checkout validation: invalid fulfilment (422) and past cut-off slot (409)
    bad_fulfil = await b.call("POST", "/api/checkout", {"idempotencyKey": key(), "customer": CUSTOMER, "fulfilment": "invalid", "lines": [line(butter, 3)]})
    assert bad_fulfil.status_code == 422

    # At Friday 20:00 London, Saturday 2026-12-12 cut-off has passed -> 409
    past_cutoff = await b.call(
        "POST",
        "/api/checkout",
        {
            "idempotencyKey": key(),
            "customer": CUSTOMER,
            "fulfilment": "delivery",
            "address": {"line1": "10 High Street", "city": "Stourbridge", "postcode": "DY9 8DU"},
            "lines": [line(butter, 3)],
            "chilledDate": "2026-12-12",
            "chilledSlotId": "am",
            "expectedTotalPence": q_mid["totalPence"],
        },
    )
    assert past_cutoff.status_code == 409 and "cut-off" in past_cutoff.json()["error"].lower()
