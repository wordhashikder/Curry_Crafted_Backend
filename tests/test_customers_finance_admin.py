"""Customers, Loyalty, Referrals, Promotions, Newsletter, FAQs, Reports, Staff & Roles and Business Settings admin APIs."""

import csv
import io
import uuid

import pytest
from sqlalchemy import select

from app.core.database import session_factory
from app.models import Customer, Order, PromoCode, RewardTransaction
from app.services.settings import SiteSettings, override_site_settings
from tests.helpers import Browser, app_client
from tests.test_products import admin
from tests.test_storefront import CUSTOMER, line, products

PASSWORD = "a-long-enough-password-1"


@pytest.fixture
async def client():
    async with app_client() as c:
        yield c


@pytest.fixture(autouse=True)
def frozen_off():
    override_site_settings(SiteSettings(frozen_range_enabled=False))
    yield
    override_site_settings(None)


def uid() -> str:
    return uuid.uuid4().hex[:8]


async def staff_member(client, a: Browser, role: str) -> Browser:
    email = f"{role.split()[0].lower()}-{uid()}@currycraft.test"
    r = await a.call("POST", "/api/admin/staff", {"name": f"{role} Tester", "email": email, "role": role, "temporaryPassword": PASSWORD})
    assert r.status_code == 200, r.json()
    b = Browser(client)
    assert (await b.call("POST", "/api/admin/auth/login", {"email": email, "password": PASSWORD})).status_code == 200
    new = "another-long-password-2"
    assert (await b.call("POST", "/api/admin/auth/password", {"currentPassword": PASSWORD, "newPassword": new, "confirmPassword": new})).status_code == 200
    return b


async def register(client, email: str | None = None, marketing: bool = False) -> tuple[Browser, str]:
    b = Browser(client)
    email = email or f"c-{uid()}@example.test"
    r = await b.call("POST", "/api/auth/register", {"name": "Reg Customer", "email": email, "phone": "07700 900123", "password": "longenough1", "confirmPassword": "longenough1", "marketingEmail": marketing})
    assert r.status_code == 200, r.json()
    return b, email


async def collect_order(b: Browser, promo: str = "", qty: int = 4, email: str | None = None, pay: bool = True) -> dict:
    chilled = next(p for p in await products(b) if p["range"] in ("chilled", "both") and p["available"])
    lines = [line(chilled, qty)]
    quote = (await b.call("POST", "/api/cart/quote", {"lines": lines, "fulfilment": "collection", "promoCode": promo})).json()["quote"]
    days = (await b.call("GET", "/api/schedule")).json()["schedule"]["collection"]
    slot = next((d["date"], s["id"]) for d in days for s in d["slots"] if s["available"])
    body = {
        "idempotencyKey": uuid.uuid4().hex,
        "customer": {**CUSTOMER, "email": email or f"g-{uid()}@example.test"},
        "lines": lines,
        "fulfilment": "collection",
        "collectionDate": slot[0],
        "collectionSlotId": slot[1],
        "promoCode": promo,
        "expectedTotalPence": quote["totalPence"],
    }
    placed = await b.call("POST", "/api/checkout", body)
    assert placed.status_code == 200, placed.json()
    ref = placed.json()["reference"]
    if pay:
        r = await b.call("POST", "/api/checkout/pay", {"reference": ref, "cardNumber": "4242424242424242", "expiry": "12/34", "cvc": "123"})
        assert r.status_code == 200
    return {"ref": ref, "quote": quote}


async def test_every_new_endpoint_needs_a_staff_session_and_the_right_role(client):
    anon = Browser(client)
    paths = [
        "/api/admin/customers", "/api/admin/customers/1", "/api/admin/customers/export", "/api/admin/guest-orders", "/api/admin/loyalty", "/api/admin/loyalty/transactions",
        "/api/admin/referrals", "/api/admin/promotions", "/api/admin/newsletter", "/api/admin/faqs", "/api/admin/payments", "/api/admin/refunds", "/api/admin/refunds/orders",
        "/api/admin/reports/sales", "/api/admin/reports/products", "/api/admin/reports/operations", "/api/admin/staff", "/api/admin/business-settings",
    ]
    for path in paths:
        assert (await anon.call("GET", path)).status_code == 401, path
    for method, path in (("PUT", "/api/admin/loyalty/config"), ("POST", "/api/admin/loyalty/adjustments"), ("POST", "/api/admin/promotions"), ("POST", "/api/admin/faqs"), ("POST", "/api/admin/staff"), ("PUT", "/api/admin/business-settings/general")):
        assert (await anon.call(method, path, {})).status_code == 401, path

    a = await admin(client)
    support = await staff_member(client, a, "Support Staff")
    assert (await support.call("GET", "/api/admin/customers")).status_code == 200
    assert (await support.call("GET", "/api/admin/guest-orders")).status_code == 200
    for path in ("/api/admin/loyalty", "/api/admin/promotions", "/api/admin/payments", "/api/admin/refunds", "/api/admin/reports/sales", "/api/admin/staff", "/api/admin/business-settings", "/api/admin/faqs"):
        assert (await support.call("GET", path)).status_code == 403, path
    finance = await staff_member(client, a, "Finance Manager")
    assert (await finance.call("GET", "/api/admin/payments")).status_code == 200
    assert (await finance.call("GET", "/api/admin/refunds")).status_code == 200
    assert (await finance.call("GET", "/api/admin/reports/sales")).status_code == 200
    assert (await finance.call("GET", "/api/admin/reports/operations")).status_code == 403
    assert (await finance.call("GET", "/api/admin/promotions")).status_code == 403
    marketing = await staff_member(client, a, "Marketing Manager")
    assert (await marketing.call("GET", "/api/admin/promotions")).status_code == 200
    assert (await marketing.call("GET", "/api/admin/loyalty")).status_code == 200
    assert (await marketing.call("POST", "/api/admin/loyalty/adjustments", {"customerId": 1, "points": 5, "reason": "nope nope"})).status_code == 403  # Super Admin only
    content = await staff_member(client, a, "Content Manager")
    assert (await content.call("GET", "/api/admin/faqs")).status_code == 200
    assert (await content.call("GET", "/api/admin/newsletter")).status_code == 403


async def test_customer_list_profile_deactivate_and_notes(client):
    a = await admin(client)
    b, email = await register(client, marketing=True)
    await collect_order(b, email=email)
    listing = (await a.call("GET", f"/api/admin/customers?q={email}")).json()
    row = listing["customers"][0]
    assert row["email"] == email and row["orders"] == 1 and row["marketing"] is True and row["active"] is True and row["points"] > 0
    assert row["creditPence"] == row["points"] * 5
    assert (await a.call("GET", "/api/admin/customers?marketing=no_consent")).status_code == 200
    profile = (await a.call("GET", f"/api/admin/customers/{row['id']}")).json()
    assert profile["customer"]["email"] == email and len(profile["orders"]) == 1 and profile["notes"] == []
    assert "passwordHash" not in str(profile) and "password_hash" not in str(profile)

    note = await a.call("POST", f"/api/admin/customers/{row['id']}/notes", {"body": "Prefers evening collection"})
    assert note.status_code == 200 and note.json()["note"]["by"]
    assert (await a.call("POST", f"/api/admin/customers/{row['id']}/notes", {"body": " "})).status_code == 422
    # Notes never reach the customer's own account responses.
    assert "evening collection" not in (await b.call("GET", "/api/auth/me")).text

    assert (await b.call("GET", "/api/account/orders")).status_code == 200
    assert (await a.call("PUT", f"/api/admin/customers/{row['id']}/active", {"active": False})).status_code == 200
    assert (await b.call("GET", "/api/account/orders")).status_code == 401  # signed out at once
    again = await Browser(client).call("POST", "/api/auth/login", {"email": email, "password": "longenough1"})
    assert again.status_code == 403 and again.json()["code"] == "account_deactivated"
    bad = await Browser(client).call("POST", "/api/auth/login", {"email": email, "password": "wrong-password"})
    assert bad.status_code == 401  # a wrong password reveals nothing about the account state
    assert (await a.call("PUT", f"/api/admin/customers/{row['id']}/active", {"active": True})).status_code == 200
    assert (await Browser(client).call("POST", "/api/auth/login", {"email": email, "password": "longenough1"})).status_code == 200
    assert (await a.call("PUT", f"/api/admin/customers/{row['id']}/active", {"active": "no"})).status_code == 422


async def test_customer_export_is_safe_and_audited(client):
    a = await admin(client)
    _, email = await register(client)
    async with session_factory()() as s:
        c = await s.scalar(select(Customer).where(Customer.email == email))
        c.name = "=HYPERLINK(\"http://evil\")"
        await s.commit()
    r = await a.call("GET", f"/api/admin/customers/export?q={email}")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(r.text)))
    assert rows[0][0] == "Name" and rows[1][0].startswith("'=")  # formula injection neutralised


async def test_guest_orders_lists_only_orders_without_an_account(client):
    a = await admin(client)
    guest = Browser(client)
    placed = await collect_order(guest, email="guest-lister@example.test")
    member, _ = await register(client)
    member_order = await collect_order(member)
    data = (await a.call("GET", "/api/admin/guest-orders?q=guest-lister")).json()
    assert [o["reference"] for o in data["orders"]] == [placed["ref"]] and data["orders"][0]["customer"]["guest"] is True
    refs = [o["reference"] for o in (await a.call("GET", "/api/admin/guest-orders")).json()["orders"]]
    assert member_order["ref"] not in refs
    oid = data["orders"][0]["id"]
    assert (await a.call("GET", f"/api/admin/guest-orders/{oid}")).status_code == 200
    registered_id = next(o["id"] for o in (await a.call("GET", f"/api/admin/orders?q={member_order['ref']}")).json()["orders"])
    assert (await a.call("GET", f"/api/admin/guest-orders/{registered_id}")).status_code == 404


async def test_loyalty_rules_are_validated_saved_audited_and_live(client):
    a = await admin(client)
    ov = (await a.call("GET", "/api/admin/loyalty")).json()
    original = ov["rules"]
    assert original["rewards"]["pointValuePence"] > 0  # the values already live on the website are what the page shows
    bad = await a.call("PUT", "/api/admin/loyalty/config", {"rewards": {**original["rewards"], "pointValuePence": 0}, "referral": original["referral"]})
    assert bad.status_code == 422 and "rewards.pointValuePence" in bad.json()["fields"]
    nolabel = await a.call("PUT", "/api/admin/loyalty/config", {"rewards": {**original["rewards"], "doublePoints": {"active": True, "label": ""}}, "referral": original["referral"]})
    assert nolabel.status_code == 422
    changed = {"rewards": {**original["rewards"], "expiryMonths": 18}, "referral": {**original["referral"], "friendPoints": 120}}
    assert (await a.call("PUT", "/api/admin/loyalty/config", changed)).status_code == 200
    live = (await Browser(client).call("GET", "/api/config")).json()["config"]
    assert live["rewards"]["expiryMonths"] == 18 and live["referral"]["friendPoints"] == 120
    assert live["delivery"]["chilled"]["chargePence"] > 0 and live["rewards"]["pointsPerPound"] == original["rewards"]["pointsPerPound"]  # nothing else touched
    assert (await a.call("PUT", "/api/admin/loyalty/config", original)).status_code == 200


async def test_loyalty_ledger_adjustment_rules(client):
    a = await admin(client)
    b, email = await register(client)
    cid = (await a.call("GET", f"/api/admin/customers?q={email}")).json()["customers"][0]["id"]
    assert (await a.call("POST", "/api/admin/loyalty/adjustments", {"customerId": cid, "points": 50, "reason": ""})).status_code == 422
    assert (await a.call("POST", "/api/admin/loyalty/adjustments", {"customerId": cid, "points": 0, "reason": "zero is no change"})).status_code == 422
    over = await a.call("POST", "/api/admin/loyalty/adjustments", {"customerId": cid, "points": -10, "reason": "Take back too much"})
    assert over.status_code == 422 and "below zero" in over.json()["fields"]["points"]
    ok = await a.call("POST", "/api/admin/loyalty/adjustments", {"customerId": cid, "points": 75, "reason": "Goodwill for a late delivery"})
    assert ok.status_code == 200 and ok.json()["balance"] == 75 and ok.json()["ref"].startswith("LT-")
    assert (await a.call("POST", "/api/admin/loyalty/adjustments", {"customerId": cid, "points": -25, "reason": "Correction of the goodwill"})).json()["balance"] == 50
    assert (await b.call("GET", "/api/account/rewards")).json()["balance"] == 50
    ledger = (await a.call("GET", f"/api/admin/loyalty/transactions?q={email}&kind=adjustment")).json()
    assert [t["points"] for t in ledger["transactions"]] == [-25, 75] and ledger["transactions"][0]["by"]
    assert (await a.call("GET", "/api/admin/loyalty/transactions/export")).status_code == 200
    assert (await a.call("POST", "/api/admin/loyalty/adjustments", {"customerId": 99999999, "points": 5, "reason": "No such customer"})).status_code == 404


async def test_referrals_page_matches_the_referral_records(client):
    a = await admin(client)
    data = (await a.call("GET", "/api/admin/referrals")).json()
    async with session_factory()() as s:
        from app.models import Referral

        n = len((await s.scalars(select(Referral))).all())
    assert data["totals"]["referrals"] == n and data["rules"]["referral"]["referrerPoints"] >= 0
    assert (await a.call("GET", "/api/admin/referrals/export")).status_code == 200


async def test_promotion_rules_validation_and_checkout_enforcement(client):
    a = await admin(client)
    code = f"T{uid().upper()}"
    assert (await a.call("POST", "/api/admin/promotions", {"code": "a b", "kind": "percent", "value": 10})).status_code == 422
    assert (await a.call("POST", "/api/admin/promotions", {"code": code, "kind": "percent", "value": 150})).status_code == 422
    assert (await a.call("POST", "/api/admin/promotions", {"code": code, "kind": "percent", "value": 10, "startsOn": "2031-05-01", "endsOn": "2031-04-01"})).status_code == 422
    made = await a.call("POST", "/api/admin/promotions", {"code": code.lower(), "kind": "percent", "value": 10, "minSpendPence": 0, "usageLimit": 2, "perCustomerLimit": 1, "description": "Test 10% off"})
    assert made.status_code == 200 and made.json()["promotion"]["code"] == code and made.json()["promotion"]["status"] == "active"
    assert (await a.call("POST", "/api/admin/promotions", {"code": code, "kind": "percent", "value": 5})).status_code == 422  # duplicate

    shopper = Browser(client)
    chilled = next(p for p in await products(shopper) if p["range"] in ("chilled", "both") and p["available"])
    lines = [line(chilled, 4)]
    q = (await shopper.call("POST", "/api/cart/quote", {"lines": lines, "fulfilment": "collection", "promoCode": code})).json()["quote"]
    assert q["promo"]["valid"] is False and "Sign in" in q["promo"]["message"]  # per-customer limits need an account
    one, _ = await register(client)
    q = (await one.call("POST", "/api/cart/quote", {"lines": lines, "fulfilment": "collection", "promoCode": code})).json()["quote"]
    assert q["promo"]["valid"] is True and q["discountPence"] == (q["subtotalPence"] * 10 + 50) // 100
    first = await collect_order(one, promo=code)
    again = (await one.call("POST", "/api/cart/quote", {"lines": lines, "fulfilment": "collection", "promoCode": code})).json()["quote"]
    assert again["promo"]["valid"] is False and "already used" in again["promo"]["message"]
    detail = (await a.call("GET", f"/api/admin/promotions/{code}")).json()
    assert detail["promotion"]["used"] == 1 and detail["redemptions"][0]["orderRef"] == first["ref"]
    two, _ = await register(client)
    await collect_order(two, promo=code)
    three, _ = await register(client)
    out = (await three.call("POST", "/api/cart/quote", {"lines": lines, "fulfilment": "collection", "promoCode": code})).json()["quote"]
    assert out["promo"]["valid"] is False and "fully redeemed" in out["promo"]["message"]
    assert (await a.call("GET", f"/api/admin/promotions?q={code}")).json()["promotions"][0]["status"] == "used_up"
    # Disable / enable.
    assert (await a.call("PUT", f"/api/admin/promotions/{code}/active", {"active": False})).json()["promotion"]["status"] == "disabled"
    gone = (await two.call("POST", "/api/cart/quote", {"lines": lines, "fulfilment": "collection", "promoCode": code})).json()["quote"]
    assert gone["promo"]["valid"] is False


async def test_promotion_dates_scope_and_new_customer_rules(client):
    a = await admin(client)
    shopper, _ = await register(client)
    chilled = next(p for p in await products(shopper) if p["range"] in ("chilled", "both") and p["available"])
    lines = [line(chilled, 4)]

    async def quote(code: str, who: Browser) -> dict:
        return (await who.call("POST", "/api/cart/quote", {"lines": lines, "fulfilment": "collection", "promoCode": code})).json()["quote"]["promo"]

    future, past, bundles, newbie = (f"{p}{uid().upper()}" for p in ("FUT", "OLD", "BUN", "NEW"))
    await a.call("POST", "/api/admin/promotions", {"code": future, "kind": "fixed", "value": 100, "startsOn": "2099-01-01"})
    assert (await quote(future, shopper))["message"] == "That code isn't valid yet."
    await a.call("POST", "/api/admin/promotions", {"code": past, "kind": "fixed", "value": 100})
    async with session_factory()() as s:
        p = await s.get(PromoCode, past)
        p.ends_on = "2020-01-01"
        await s.commit()
    assert (await quote(past, shopper))["message"] == "That code has expired."
    assert (await a.call("PUT", f"/api/admin/promotions/{past}/active", {"active": True})).status_code == 409  # an expired code can't be switched back on
    await a.call("POST", "/api/admin/promotions", {"code": bundles, "kind": "percent", "value": 10, "scope": "bundles"})
    assert "only applies to bundles" in (await quote(bundles, shopper))["message"]
    await a.call("POST", "/api/admin/promotions", {"code": newbie, "kind": "fixed", "value": 100, "newCustomersOnly": True})
    assert (await quote(newbie, shopper))["valid"] is True
    await collect_order(shopper)
    assert "new customers only" in (await quote(newbie, shopper))["message"]


async def test_newsletter_consent_flow_and_unsubscribe(client):
    a = await admin(client)
    email = f"news-{uid()}@example.test"
    anon = Browser(client)
    assert (await anon.call("POST", "/api/forms/newsletter", {"email": email})).status_code == 422  # consent is required
    assert (await anon.call("POST", "/api/forms/newsletter", {"email": email, "consent": True})).status_code == 200
    sub = (await a.call("GET", f"/api/admin/newsletter?q={email}")).json()["subscribers"][0]
    assert sub["status"] == "subscribed" and sub["consent"] is True and sub["consentedAt"]
    assert (await a.call("PUT", f"/api/admin/newsletter/{sub['id']}/status", {"status": "subscribed"})).status_code == 422  # staff can't subscribe anyone
    off = await a.call("PUT", f"/api/admin/newsletter/{sub['id']}/status", {"status": "unsubscribed"})
    assert off.json()["subscriber"]["status"] == "unsubscribed" and off.json()["subscriber"]["unsubscribedAt"]
    assert (await anon.call("POST", "/api/forms/newsletter", {"email": email, "consent": True})).status_code == 200  # they sign up again themselves
    assert (await a.call("GET", f"/api/admin/newsletter?q={email}")).json()["subscribers"][0]["status"] == "subscribed"
    assert "Consent given" in (await a.call("GET", "/api/admin/newsletter/export")).text


async def test_faq_crud_order_and_public_visibility(client):
    a = await admin(client)
    assert (await a.call("POST", "/api/admin/faqs", {"question": "?", "answer": ""})).status_code == 422
    one = (await a.call("POST", "/api/admin/faqs", {"question": f"Do you cater for parties {uid()}?", "answer": "Yes, tell us how many guests.\nWe reply in a day.", "category": "Catering"})).json()["faq"]
    two = (await a.call("POST", "/api/admin/faqs", {"question": f"Can I freeze the curries {uid()}?", "answer": "Yes, within 24 hours.", "category": "Food", "active": False})).json()["faq"]
    public = (await Browser(client).call("GET", "/api/faqs")).json()["faqs"]
    assert one["question"] in [f["question"] for f in public] and two["question"] not in [f["question"] for f in public]  # hidden items never show
    assert (await a.call("PUT", f"/api/admin/faqs/{two['id']}/active", {"active": True})).status_code == 200
    ids = [f["id"] for f in (await Browser(client).call("GET", "/api/faqs")).json()["faqs"]]
    assert ids.index(one["id"]) < ids.index(two["id"])
    await a.call("PUT", f"/api/admin/faqs/{two['id']}/move", {"direction": "up"})
    ids = [f["id"] for f in (await Browser(client).call("GET", "/api/faqs")).json()["faqs"]]
    assert ids.index(two["id"]) < ids.index(one["id"])
    edited = await a.call("PUT", f"/api/admin/faqs/{one['id']}", {"question": one["question"], "answer": "Updated answer text", "category": "Catering", "active": True})
    assert edited.json()["faq"]["answer"] == "Updated answer text"
    assert (await a.call("DELETE", f"/api/admin/faqs/{one['id']}", {})).status_code == 200
    assert (await a.call("DELETE", f"/api/admin/faqs/{one['id']}", {})).status_code == 404
    listing = (await a.call("GET", "/api/admin/faqs?status=published")).json()
    assert listing["faqs"] and all(f["active"] for f in listing["faqs"])


async def test_reports_are_computed_from_real_orders(client):
    a = await admin(client)
    before = (await a.call("GET", "/api/admin/reports/sales?days=30")).json()["kpis"]
    b, _ = await register(client)
    placed = await collect_order(b)
    after = (await a.call("GET", "/api/admin/reports/sales?days=30")).json()
    total = placed["quote"]["totalPence"]
    assert after["kpis"]["revenuePence"] == before["revenuePence"] + total and after["kpis"]["orders"] == before["orders"] + 1
    assert len(after["daily"]) == 14 and len(after["weekly"]) == 8 and after["daily"][-1]["revenuePence"] >= total
    assert after["kpis"]["averageOrderPence"] == round(after["kpis"]["revenuePence"] / after["kpis"]["orders"])
    prods = (await a.call("GET", "/api/admin/reports/products?days=30")).json()
    assert prods["topProducts"] and prods["totals"]["units"] > 0 and isinstance(prods["categories"], list)
    ops = (await a.call("GET", "/api/admin/reports/operations?days=30")).json()
    assert {f["type"] for f in ops["fulfilment"]} >= {"collection"} and ops["production"]["ordersToPack"] >= 1
    for kind in ("sales", "products", "operations"):
        r = await a.call("GET", f"/api/admin/reports/{kind}/export?days=30")
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    weird = (await a.call("GET", "/api/admin/reports/sales?days=45")).json()
    assert weird["days"] == 30  # unknown periods fall back to the default


async def test_staff_accounts_roles_and_guard_rails(client):
    a = await admin(client)
    me = (await a.call("GET", "/api/admin/auth/me")).json()["staff"]
    overview = (await a.call("GET", "/api/admin/staff")).json()
    assert overview["matrix"]["roles"] and overview["matrix"]["rows"] and any(s["isYou"] for s in overview["staff"])
    assert "passwordHash" not in str(overview)
    row = {r["slug"]: r["access"] for r in overview["matrix"]["rows"]}
    assert row["payments"]["Finance Manager"] is True and row["payments"]["Support Staff"] is False and row["staff"]["Marketing Manager"] is False

    email = f"new-{uid()}@currycraft.test"
    bad = await a.call("POST", "/api/admin/staff", {"name": "X", "email": "nope", "role": "Wizard", "temporaryPassword": "short"})
    assert bad.status_code == 422 and {"name", "email", "role", "temporaryPassword"} <= set(bad.json()["fields"])
    created = await a.call("POST", "/api/admin/staff", {"name": "New Person", "email": email, "role": "Order Manager", "temporaryPassword": PASSWORD})
    assert created.status_code == 200
    sid = created.json()["staff"]["id"]
    assert (await a.call("POST", "/api/admin/staff", {"name": "Dup", "email": email.upper(), "role": "Order Manager"})).status_code == 422
    invited = await a.call("POST", "/api/admin/staff", {"name": "Invited Person", "email": f"inv-{uid()}@currycraft.test", "role": "Content Manager"})
    assert invited.status_code == 200 and invited.json()["invited"] is True
    # New person must change the temporary password first.
    nb = Browser(client)
    login = await nb.call("POST", "/api/admin/auth/login", {"email": email, "password": PASSWORD})
    assert login.status_code == 200 and login.json()["staff"]["mustChangePassword"] is True
    assert (await nb.call("GET", "/api/admin/orders")).status_code == 403

    # Role change signs them out; guard rails hold.
    assert (await a.call("PUT", f"/api/admin/staff/{sid}/role", {"role": "Wizard"})).status_code == 422
    assert (await a.call("PUT", f"/api/admin/staff/{sid}/role", {"role": "Product Manager"})).json()["staff"]["role"] == "Product Manager"
    assert (await nb.call("GET", "/api/admin/auth/me")).status_code == 401
    assert (await a.call("PUT", f"/api/admin/staff/{me['id']}/role", {"role": "Support Staff"})).status_code == 409  # not your own role
    assert (await a.call("PUT", f"/api/admin/staff/{me['id']}/active", {"active": False})).status_code == 409
    assert (await a.call("PUT", f"/api/admin/staff/{sid}/active", {"active": False})).json()["staff"]["active"] is False
    nb2 = Browser(client)
    assert (await nb2.call("POST", "/api/admin/auth/login", {"email": email, "password": PASSWORD})).status_code == 403
    assert (await a.call("POST", f"/api/admin/staff/{sid}/invite", {})).status_code == 409  # inactive accounts get no invitation
    assert (await a.call("PUT", f"/api/admin/staff/{sid}/active", {"active": True})).json()["staff"]["active"] is True
    assert (await a.call("POST", f"/api/admin/staff/{sid}/invite", {})).status_code == 200
    # The only Super Admin can't be demoted by someone else either.
    other = await a.call("POST", "/api/admin/staff", {"name": "Second Admin", "email": f"sa-{uid()}@currycraft.test", "role": "Super Admin", "temporaryPassword": PASSWORD})
    assert other.status_code == 200
    sa2 = other.json()["staff"]["id"]
    assert (await a.call("PUT", f"/api/admin/staff/{sa2}/role", {"role": "Support Staff"})).status_code == 200  # two admins: allowed
    assert (await a.call("PUT", f"/api/admin/staff/{sa2}/active", {"active": False})).status_code == 200


async def test_business_settings_hide_secrets_and_save_only_their_keys(client, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_VERY_SECRET_VALUE")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_VERY_SECRET_VALUE")
    get_settings.cache_clear()
    try:
        a = await admin(client)
        r = await a.call("GET", "/api/admin/business-settings")
        assert r.status_code == 200
        assert "VERY_SECRET" not in r.text and "sk_test" not in r.text and "whsec_" not in r.text
        data = r.json()
        stripe = next(i for i in data["integrations"] if i["key"] == "stripe")
        assert stripe["connected"] is True and "TEST" in stripe["detail"]
        assert set(data) >= {"general", "delivery", "collection", "products", "commercial", "loyalty", "integrations"}
        before = (await Browser(client).call("GET", "/api/config")).json()["config"]
        bad = await a.call("PUT", "/api/admin/business-settings/general", {"email": "nope", "phone": "", "address": "", "hours": ""})
        assert bad.status_code == 422 and {"email", "phone", "address", "hours"} <= set(bad.json()["fields"])
        ok = await a.call("PUT", "/api/admin/business-settings/general", {"email": "hello@currycrafted.co.uk", "phone": "+44 1923 000000", "address": "Unit 1, Test Park, Watford", "hours": "Mon-Fri 9am-5pm"})
        assert ok.status_code == 200
        after = (await Browser(client).call("GET", "/api/config")).json()["config"]
        assert after["contact"]["email"] == "hello@currycrafted.co.uk" and after["contact"]["phone"] == "+44 1923 000000"
        assert {k: v for k, v in after.items() if k != "contact"} == {k: v for k, v in before.items() if k != "contact"}
        coll = data["collection"]
        badc = await a.call("PUT", "/api/admin/business-settings/collection", {**coll, "capacityPerSlot": 0})
        assert badc.status_code == 422
        okc = await a.call("PUT", "/api/admin/business-settings/collection", {"enabled": coll["enabled"], "minOrderPence": coll["minOrderPence"], "leadHours": coll["leadHours"], "capacityPerSlot": coll["capacityPerSlot"], "location": coll["location"]})
        assert okc.status_code == 200
        assert (await Browser(client).call("GET", "/api/config")).json()["config"]["collection"]["slots"] == before["collection"]["slots"]
        assert (await a.call("PUT", "/api/admin/business-settings/commercial", {"guestCheckout": "yes"})).status_code == 422
    finally:
        get_settings.cache_clear()


async def test_orders_and_rewards_still_work_for_existing_points_rows(client):
    """The new adjustment kind and created_by column must not disturb the customer's own rewards page."""
    a = await admin(client)
    b, email = await register(client)
    cid = (await a.call("GET", f"/api/admin/customers?q={email}")).json()["customers"][0]["id"]
    await a.call("POST", "/api/admin/loyalty/adjustments", {"customerId": cid, "points": 40, "reason": "Welcome gift from staff"})
    rewards = (await b.call("GET", "/api/account/rewards")).json()
    assert rewards["balance"] == 40 and any(h["kind"] == "adjustment" for h in rewards["history"])
    async with session_factory()() as s:
        n = len((await s.scalars(select(RewardTransaction).where(RewardTransaction.customer_id == cid))).all())
        assert n == 1
        assert (await s.scalar(select(Order.id).where(Order.customer_id == cid))) is None


async def test_social_links_are_validated_saved_and_published(client):
    """Admin can set the footer's social links: https links on each platform's own domain, blanks allowed, other contact data untouched."""
    from app.core.config import get_settings

    get_settings.cache_clear()
    a = await admin(client)
    base = {"email": "hello@currycrafted.co.uk", "phone": "+44 1923 000000", "address": "Unit 1, Test Park, Watford", "hours": "Mon-Fri 9am-5pm"}
    overview = (await a.call("GET", "/api/admin/business-settings")).json()["general"]
    assert overview["social"] == {"facebook": "", "instagram": "", "tiktok": "", "x": "", "youtube": ""}

    bad = await a.call("PUT", "/api/admin/business-settings/general", {**base, "social": {
        "facebook": "http://www.facebook.com/curry", "instagram": "https://evil.example/instagram.com/x", "tiktok": "javascript:alert(1)",
        "x": "https://user:pw@x.com/curry", "youtube": "https://www.youtube.com/@curry crafted"}})
    assert bad.status_code == 422 and {"facebook", "instagram", "tiktok", "x", "youtube"} <= set(bad.json()["fields"])
    assert (await a.call("PUT", "/api/admin/business-settings/general", {**base, "social": "nope"})).status_code == 422
    # a failed save changes nothing
    assert (await Browser(client).call("GET", "/api/config")).json()["config"]["contact"].get("social", {}).get("facebook", "") == ""

    ok = await a.call("PUT", "/api/admin/business-settings/general", {**base, "social": {
        "facebook": "  https://www.facebook.com/currycrafted ", "instagram": "instagram.com/currycrafted/", "tiktok": "", "x": "https://twitter.com/currycrafted#top", "youtube": ""}})
    assert ok.status_code == 200
    saved = ok.json()["general"]["social"]
    assert saved == {"facebook": "https://www.facebook.com/currycrafted", "instagram": "https://instagram.com/currycrafted/", "tiktok": "", "x": "https://twitter.com/currycrafted", "youtube": ""}
    public = (await Browser(client).call("GET", "/api/config")).json()["config"]["contact"]
    assert public["social"] == saved and public["email"] == "hello@currycrafted.co.uk"

    # an older form that sends no "social" key leaves the saved links alone; an explicit blank clears one link
    assert (await a.call("PUT", "/api/admin/business-settings/general", {**base, "phone": "+44 1923 111111"})).status_code == 200
    assert (await Browser(client).call("GET", "/api/config")).json()["config"]["contact"]["social"] == saved
    cleared = await a.call("PUT", "/api/admin/business-settings/general", {**base, "social": {**saved, "facebook": ""}})
    assert cleared.status_code == 200 and cleared.json()["general"]["social"]["facebook"] == "" and cleared.json()["general"]["social"]["instagram"] == saved["instagram"]
