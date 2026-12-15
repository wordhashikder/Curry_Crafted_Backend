"""Stripe hosted Checkout: session creation, signed webhooks, duplicate protection, return-page sync, refunds.

Stripe itself can't be reached from the test environment, so `fake_stripe` plays its API and the tests sign webhook
payloads with a test secret exactly like Stripe does.
"""

import json
import time
import uuid
from typing import Any

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.core.database import session_factory
from app.core.http import ApiError
from app.models import Order, Payment, RewardTransaction
from app.services import stripe_client
from app.services.settings import SiteSettings, override_site_settings
from tests.helpers import Browser, app_client
from tests.test_products import admin
from tests.test_storefront import CUSTOMER, line, products

SECRET = "whsec_test_secret_value"


class FakeStripe:
    """Records calls and answers like the Stripe REST API."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.sessions: dict[str, dict[str, Any]] = {}
        self.fail_refund = False

    async def request(self, method: str, path: str, data: dict[str, Any] | None = None, idempotency_key: str | None = None) -> dict[str, Any]:
        self.calls.append((method, path, data or {}))
        if method == "POST" and path == "/v1/checkout/sessions":
            sid = f"cs_test_{uuid.uuid4().hex[:12]}"
            assert data and data["line_items"][0]["price_data"]["currency"] == "gbp"
            session = {"id": sid, "url": f"https://checkout.stripe.test/c/{sid}", "status": "open", "payment_status": "unpaid", "amount_total": data["line_items"][0]["price_data"]["unit_amount"], "currency": "gbp", "metadata": data["metadata"]}
            self.sessions[sid] = session
            return dict(session)
        if method == "GET" and path.startswith("/v1/checkout/sessions/"):
            sid = path.split("/")[4].split("?")[0]
            return dict(self.sessions[sid])
        if method == "POST" and path.endswith("/expire"):
            self.sessions[path.split("/")[4]]["status"] = "expired"
            return {}
        if method == "POST" and path == "/v1/refunds":
            if self.fail_refund:
                raise stripe_client.StripeError("The charge has already been refunded.", "charge_already_refunded", 400)
            assert data and data["payment_intent"].startswith("pi_")
            return {"id": f"re_{uuid.uuid4().hex[:10]}", "status": "succeeded", "amount": data["amount"], "payment_intent": data["payment_intent"]}
        raise AssertionError(f"unexpected Stripe call {method} {path}")

    def pay(self, sid: str) -> dict[str, Any]:
        """The customer pays on Stripe's page: returns the Checkout Session as Stripe would send it."""
        s = self.sessions[sid]
        s.update(status="complete", payment_status="paid", payment_intent=f"pi_{sid[-10:]}")
        return dict(s)


@pytest.fixture
def fake(monkeypatch):
    f = FakeStripe()
    monkeypatch.setattr(stripe_client, "_request", f.request)
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_123")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("PUBLIC_SITE_URL", "https://shop.example.test")
    get_settings.cache_clear()
    override_site_settings(SiteSettings(frozen_range_enabled=False))
    yield f
    override_site_settings(None)
    get_settings.cache_clear()


@pytest.fixture
async def client():
    async with app_client() as c:
        yield c


async def place(b: Browser, qty: int = 4) -> tuple[str, dict]:
    chilled = next(p for p in await products(b) if p["range"] in ("chilled", "both") and p["available"])
    lines = [line(chilled, qty)]
    quote = (await b.call("POST", "/api/cart/quote", {"lines": lines, "fulfilment": "collection"})).json()["quote"]
    days = (await b.call("GET", "/api/schedule")).json()["schedule"]["collection"]
    slot = next((d["date"], s["id"]) for d in days for s in d["slots"] if s["available"])
    body = {
        "idempotencyKey": uuid.uuid4().hex,
        "customer": {**CUSTOMER, "email": f"s-{uuid.uuid4().hex[:6]}@example.test"},
        "lines": lines,
        "fulfilment": "collection",
        "collectionDate": slot[0],
        "collectionSlotId": slot[1],
        "expectedTotalPence": quote["totalPence"],
    }
    r = await b.call("POST", "/api/checkout", body)
    assert r.status_code == 200, r.json()
    return r.json()["reference"], {"body": body, "result": r.json(), "total": quote["totalPence"]}


async def webhook(client, event: dict, secret: str = SECRET, ts: int | None = None, tamper: bool = False):
    payload = json.dumps(event).encode()
    header = stripe_client.sign(payload, secret, ts)
    if tamper:
        payload = payload.replace(b"cs_test", b"cs_evil")
    return await client.post("/api/v1/stripe/webhook", content=payload, headers={"stripe-signature": header, "content-type": "application/json"})


def completed(session: dict, event_id: str | None = None) -> dict:
    return {"id": event_id or f"evt_{uuid.uuid4().hex[:12]}", "type": "checkout.session.completed", "data": {"object": session}}


async def order_row(ref: str) -> Order:
    async with session_factory()() as s:
        return await s.scalar(select(Order).where(Order.reference == ref))


async def test_checkout_returns_stripe_url_and_never_trusts_the_browser(client, fake):
    b = Browser(client)
    assert (await b.call("GET", "/api/config")).json()["stripeEnabled"] is True
    ref, info = await place(b)
    pay = info["result"]["payment"]
    assert pay["mode"] == "stripe" and pay["url"].startswith("https://checkout.stripe.test/c/cs_test_")
    _method, _path, sent = next(c for c in fake.calls if c[1] == "/v1/checkout/sessions" and c[0] == "POST")
    assert sent["line_items"][0]["price_data"]["unit_amount"] == info["total"]
    assert sent["success_url"] == f"https://shop.example.test/checkout/confirmation/{ref}"
    assert sent["cancel_url"] == "https://shop.example.test/checkout?payment=cancelled"
    # The demo card form must not be usable for a Stripe order, and arriving back from Stripe proves nothing.
    r = await b.call("POST", "/api/checkout/pay", {"reference": ref, "cardNumber": "4242424242424242", "expiry": "12/34", "cvc": "123"})
    assert r.status_code == 409
    order = (await b.call("GET", f"/api/orders/{ref}")).json()["order"]
    assert order["paymentStatus"] == "unpaid" and order["status"] == "pending_payment" and order["paymentMode"] == "stripe"
    # Submitting the same attempt again returns the same, still-open Stripe page.
    again = await b.call("POST", "/api/checkout", info["body"])
    assert again.json()["payment"]["url"] == pay["url"]


async def test_webhook_signature_age_and_secret_are_enforced(client, fake):
    b = Browser(client)
    ref, info = await place(b)
    sid = info["result"]["payment"]["url"].rsplit("/", 1)[1]
    event = completed(fake.pay(sid))
    assert (await webhook(client, event, secret="whsec_wrong")).status_code == 400
    assert (await webhook(client, event, tamper=True)).status_code == 400
    assert (await webhook(client, event, ts=int(time.time()) - 3600)).status_code == 400  # replay of an old capture
    assert (await client.post("/api/v1/stripe/webhook", content=json.dumps(event), headers={"content-type": "application/json"})).status_code == 400
    assert (await order_row(ref)).payment_status == "unpaid"


async def test_signed_webhook_pays_the_order_once_even_if_delivered_twice(client, fake):
    me = Browser(client)
    assert (await me.call("POST", "/api/auth/login", {"email": "demo@currycrafted.test", "password": "Curry1234!"})).status_code == 200
    ref, info = await place(me)
    sid = info["result"]["payment"]["url"].rsplit("/", 1)[1]
    async with session_factory()() as s:
        before = len((await s.scalars(select(RewardTransaction))).all())
    event = completed(fake.pay(sid), "evt_same_once")
    first = await webhook(client, event)
    assert first.status_code == 200 and first.json()["outcome"] == "processed"
    second = await webhook(client, event)  # Stripe retries / duplicates
    assert second.json()["outcome"] == "duplicate"
    third = await webhook(client, completed(fake.sessions[sid], "evt_other_id"))  # a different event for the same payment
    assert third.status_code == 200
    order = await order_row(ref)
    assert order.payment_status == "paid" and order.status == "confirmed" and order.payment_mode == "stripe" and order.paid_at
    async with session_factory()() as s:
        earned = (await s.scalars(select(RewardTransaction).where(RewardTransaction.order_id == order.id, RewardTransaction.kind == "earn"))).all()
        pay = await s.scalar(select(Payment).where(Payment.order_id == order.id))
        assert len(earned) == 1  # points awarded exactly once
        assert pay.status == "succeeded" and pay.webhook_verified and pay.payment_intent_id.startswith("pi_")
    assert before >= 0


async def test_amount_mismatch_is_not_accepted(client, fake):
    b = Browser(client)
    ref, info = await place(b)
    sid = info["result"]["payment"]["url"].rsplit("/", 1)[1]
    session = fake.pay(sid)
    session["amount_total"] = 1
    assert (await webhook(client, completed(session))).status_code == 200
    order = await order_row(ref)
    assert order.payment_status == "unpaid"


async def test_expired_session_releases_the_order(client, fake):
    b = Browser(client)
    ref, info = await place(b)
    sid = info["result"]["payment"]["url"].rsplit("/", 1)[1]
    ev = {"id": f"evt_{uuid.uuid4().hex[:10]}", "type": "checkout.session.expired", "data": {"object": {"id": sid, "status": "expired"}}}
    assert (await webhook(client, ev)).status_code == 200
    order = await order_row(ref)
    assert order.status == "cancelled" and order.payment_status == "failed"
    # An unrelated event type is acknowledged and ignored.
    other = await webhook(client, {"id": "evt_x1", "type": "customer.created", "data": {"object": {}}})
    assert other.json()["outcome"] == "ignored"


async def test_return_page_syncs_with_stripe_when_webhook_is_late(client, fake):
    b = Browser(client)
    ref, info = await place(b)
    sid = info["result"]["payment"]["url"].rsplit("/", 1)[1]
    assert (await b.call("GET", f"/api/orders/{ref}?sync=1")).json()["order"]["paymentStatus"] == "unpaid"  # not paid at Stripe yet
    fake.pay(sid)
    got = (await b.call("GET", f"/api/orders/{ref}?sync=1")).json()["order"]
    assert got["paymentStatus"] == "paid" and got["status"] == "confirmed"
    async with session_factory()() as s:
        pay = await s.scalar(select(Payment).where(Payment.session_id == sid))
        assert pay.webhook_verified is False  # confirmed by lookup, not by a signed event
    # The late webhook then changes nothing.
    assert (await webhook(client, completed(fake.sessions[sid]))).status_code == 200
    assert (await order_row(ref)).payment_status == "paid"


async def test_webhook_is_off_without_a_secret(client, monkeypatch):
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    get_settings.cache_clear()
    try:
        r = await webhook(client, {"id": "evt_1", "type": "x", "data": {"object": {}}})
        assert r.status_code == 404
    finally:
        get_settings.cache_clear()


async def paid_stripe_order(client, fake) -> tuple[str, int]:
    b = Browser(client)
    ref, info = await place(b, qty=5)
    sid = info["result"]["payment"]["url"].rsplit("/", 1)[1]
    assert (await webhook(client, completed(fake.pay(sid)))).status_code == 200
    return ref, info["total"]


async def test_refunds_are_permissioned_validated_partial_then_full(client, fake):
    ref, total = await paid_stripe_order(client, fake)
    a = await admin(client)
    order_id = (await order_row(ref)).id
    # Payments page shows the record; refunds page lists nothing yet.
    pays = (await a.call("GET", f"/api/admin/payments?q={ref}")).json()
    assert pays["payments"][0]["status"] == "succeeded" and pays["payments"][0]["webhook"] == "verified" and pays["stripe"]["connected"] is True
    assert (await Browser(client).call("POST", "/api/admin/refunds", {"orderId": order_id, "amountPence": 100, "reason": "x"})).status_code == 401
    # Validation.
    r = await a.call("POST", "/api/admin/refunds", {"orderId": order_id, "amountPence": 0, "reason": "Late delivery"})
    assert r.status_code == 422 and "amount" in r.json()["fields"]
    r = await a.call("POST", "/api/admin/refunds", {"orderId": order_id, "amountPence": total + 1, "reason": "Late delivery"})
    assert r.status_code == 422 and "amount" in r.json()["fields"]
    r = await a.call("POST", "/api/admin/refunds", {"orderId": order_id, "amountPence": 100, "reason": ""})
    assert r.status_code == 422 and "reason" in r.json()["fields"]
    # Partial, then the rest.
    r = await a.call("POST", "/api/admin/refunds", {"orderId": order_id, "amountPence": 100, "reason": "Missing portion"})
    assert r.status_code == 200 and r.json()["refund"]["status"] == "succeeded"
    assert (await order_row(ref)).refunded_pence == 100 and (await order_row(ref)).status == "confirmed"
    over = await a.call("POST", "/api/admin/refunds", {"orderId": order_id, "amountPence": total, "reason": "Too much"})
    assert over.status_code == 422
    rest = await a.call("POST", "/api/admin/refunds", {"orderId": order_id, "reason": "Order cancelled by the customer"})  # no amount = everything left
    assert rest.status_code == 200 and rest.json()["refund"]["amountPence"] == total - 100
    order = await order_row(ref)
    assert order.status == "refunded" and order.refunded_pence == total
    sent = [c for c in fake.calls if c[1] == "/v1/refunds"]
    assert [c[2]["amount"] for c in sent] == [100, total - 100]
    nothing_left = await a.call("POST", "/api/admin/refunds", {"orderId": order_id, "amountPence": 1, "reason": "again"})
    assert nothing_left.status_code == 422
    listing = (await a.call("GET", f"/api/admin/refunds?q={ref}")).json()
    assert len(listing["refunds"]) == 2 and listing["refunds"][0]["issuedBy"]
    csv_text = (await a.call("GET", "/api/admin/refunds/export")).text
    assert "RF-" in csv_text and ref in csv_text


async def test_refund_failure_is_recorded_and_changes_nothing(client, fake):
    ref, _total = await paid_stripe_order(client, fake)
    a = await admin(client)
    order_id = (await order_row(ref)).id
    fake.fail_refund = True
    r = await a.call("POST", "/api/admin/refunds", {"orderId": order_id, "amountPence": 200, "reason": "Test"})
    assert r.status_code == 502
    assert (await order_row(ref)).refunded_pence == 0
    listing = (await a.call("GET", f"/api/admin/refunds?q={ref}")).json()
    assert listing["refunds"][0]["status"] == "failed"


async def test_demo_orders_cannot_be_refunded_through_stripe(client, fake):
    a = await admin(client)
    async with session_factory()() as s:
        demo = await s.scalar(select(Order).where(Order.payment_mode == "demo", Order.payment_status == "paid"))
    assert demo is not None
    r = await a.call("POST", "/api/admin/refunds", {"orderId": demo.id, "amountPence": 100, "reason": "Test"})
    assert r.status_code == 409


async def test_stripe_dashboard_refund_is_mirrored_by_webhook(client, fake):
    ref, _total = await paid_stripe_order(client, fake)
    order = await order_row(ref)
    async with session_factory()() as s:
        pi = (await s.scalar(select(Payment).where(Payment.order_id == order.id))).payment_intent_id
    ev = {"id": f"evt_{uuid.uuid4().hex[:10]}", "type": "refund.created", "data": {"object": {"id": "re_dash_1", "payment_intent": pi, "amount": 300, "status": "succeeded"}}}
    assert (await webhook(client, ev)).status_code == 200
    assert (await order_row(ref)).refunded_pence == 300
    ev2 = {**ev, "id": f"evt_{uuid.uuid4().hex[:10]}", "type": "refund.updated"}  # same refund again: no double counting
    assert (await webhook(client, ev2)).status_code == 200
    assert (await order_row(ref)).refunded_pence == 300


def test_signature_helper_matches_stripes_scheme():
    payload = b'{"id":"evt_1","type":"x"}'
    header = stripe_client.sign(payload, "whsec_a", 1_700_000_000)
    assert stripe_client.verify_webhook(payload, header, "whsec_a", now=1_700_000_010)["id"] == "evt_1"
    with pytest.raises(ApiError):
        stripe_client.verify_webhook(payload, header, "whsec_b", now=1_700_000_010)
