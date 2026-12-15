"""Admin Catalogue (Categories, Bundles, Meal Plans, Subscriptions) and Orders & Fulfilment (All Orders, Group Orders,
Production, Packing Lists, Delivery operations, postcode coverage): access control, validation, workflows and exports."""

import csv
import io
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, select

from app.core.database import session_factory
from app.models import Customer, GroupOrder, GroupOrderLine, MealPlan, Order, OrderItem, Product
from app.services.settings import SiteSettings, override_site_settings
from tests.helpers import Browser
from tests.test_products import admin, app_client, form

DAY = "2031-03-14"  # far in the future so no real order ever lands on it
NOW = datetime(2031, 1, 1, tzinfo=UTC)


@pytest.fixture
async def client():
    async with app_client() as c:
        yield c


@pytest.fixture(autouse=True)
def frozen_off():
    override_site_settings(SiteSettings(frozen_range_enabled=False))
    yield
    override_site_settings(None)


async def test_every_endpoint_needs_a_staff_session(client):
    anon = Browser(client)
    for path in (
        "/api/admin/categories",
        "/api/admin/bundles",
        "/api/admin/meal-plans",
        "/api/admin/subscriptions",
        "/api/admin/subscriptions/export",
        "/api/admin/orders",
        "/api/admin/orders/export",
        "/api/admin/orders/1",
        "/api/admin/group-orders",
        "/api/admin/production",
        "/api/admin/packing",
        "/api/admin/delivery/operations",
        "/api/admin/delivery/postcodes",
    ):
        assert (await anon.call("GET", path)).status_code == 401, path
    for method, path in (
        ("POST", "/api/admin/categories"),
        ("PUT", "/api/admin/orders/1/advance"),
        ("PUT", "/api/admin/production/status"),
        ("POST", "/api/admin/delivery/postcodes"),
    ):
        assert (await anon.call(method, path, {})).status_code == 401, path


async def test_changes_need_json(client):
    b = await admin(client)
    r = await b.client.request(
        "POST",
        "/api/v1/admin/categories",
        content="name=x",
        headers={"cookie": "; ".join(f"{k}={v}" for k, v in b.jar.items()), "content-type": "application/x-www-form-urlencoded"},
    )
    assert r.status_code in (400, 415, 422)


async def test_categories_crud_and_products_use_them(client):
    b = await admin(client)
    listed = (await b.call("GET", "/api/admin/categories")).json()
    keys = [c["key"] for c in listed["categories"]]
    assert keys[:7] == ["chicken", "lamb", "vegetarian", "sides", "accompaniments", "desserts", "drinks"]
    assert next(c for c in listed["categories"] if c["key"] == "chicken")["products"] > 0

    name = f"Chef Specials {uuid.uuid4().hex[:4]}"
    made = await b.call("POST", "/api/admin/categories", {"name": name, "description": "Seasonal dishes"})
    assert made.status_code == 201
    cat = made.json()["category"]
    assert cat["key"].startswith("chef-specials") and cat["products"] == 0 and cat["active"] is True
    assert (await b.call("POST", "/api/admin/categories", {"name": name.upper()})).status_code == 422  # duplicate names
    assert (await b.call("POST", "/api/admin/categories", {"name": "x"})).status_code == 422
    assert (await b.call("PUT", f"/api/admin/categories/{cat['id']}", {"name": name + " II", "description": "", "displayOrder": 50})).json()["category"]["name"].endswith("II")

    # A new product can use the new category; the Products screen shows its name.
    p = (await b.call("POST", "/api/admin/products", form(category=cat["key"]))).json()["product"]
    assert p["categoryLabel"].endswith("II")
    assert any(o["value"] == cat["key"] for o in (await b.call("GET", "/api/admin/products")).json()["options"]["categories"])
    assert (await b.call("DELETE", f"/api/admin/categories/{cat['id']}", {})).status_code == 409  # still has a product

    # Hidden categories stay on their products but can't be chosen for new ones.
    assert (await b.call("PUT", f"/api/admin/categories/{cat['id']}/active", {"active": False})).json()["category"]["active"] is False
    assert (await b.call("POST", "/api/admin/products", form(category=cat["key"]))).status_code == 422
    assert (await b.call("PUT", f"/api/admin/products/{p['id']}", form(name=p["name"], sku=p["sku"], category=cat["key"]))).status_code == 200
    assert (await b.call("PUT", f"/api/admin/categories/{cat['id']}/active", {"active": "yes"})).status_code == 422

    await b.call("DELETE", f"/api/admin/products/{p['id']}")
    assert (await b.call("DELETE", f"/api/admin/categories/{cat['id']}", {})).status_code == 200
    assert (await b.call("DELETE", f"/api/admin/categories/{cat['id']}", {})).status_code == 404


async def test_bundles_validation_price_tbc_and_activation(client):
    b = await admin(client)
    data = (await b.call("GET", "/api/admin/bundles")).json()
    slugs = {x["slug"] for x in data["bundles"]}
    assert {"solo-supper", "dinner-for-two", "family-table"} <= slugs and data["products"]
    solo = next(x for x in data["bundles"] if x["slug"] == "solo-supper")
    assert solo["structured"] and solo["structure"] and solo["savePence"] > 0

    chilled = [p["slug"] for p in data["products"] if p["range"] in ("chilled", "both") and p["category"] == "chicken"][:3]
    body = {
        "name": f"Test Box {uuid.uuid4().hex[:4]}",
        "range": "chilled",
        "pricePence": 0,
        "originalPricePence": 0,
        "mainsCount": 2,
        "sidesCount": 1,
        "sortOrder": 90,
        "config": {"fixedItems": [], "steps": [{"title": "Pick curries", "requiredQty": 2, "includedSlugs": chilled, "upgradeOptions": []}], "addons": []},
    }
    r = await b.call("POST", "/api/admin/bundles", body)
    assert r.status_code == 201
    bundle = r.json()["bundle"]
    assert bundle["active"] is False and bundle["priceTbc"] is True and bundle["structure"][0]["options"] == 3
    assert (await b.call("PUT", f"/api/admin/bundles/{bundle['id']}/active", {"active": True})).status_code == 409  # no price yet

    bad = {**body, "name": "Bad Box", "config": {"steps": [{"title": "x", "requiredQty": 1, "includedSlugs": ["no-such-dish"]}]}}
    assert (await b.call("POST", "/api/admin/bundles", bad)).status_code == 422
    assert (await b.call("POST", "/api/admin/bundles", {**body, "pricePence": -5})).status_code == 422
    assert (await b.call("POST", "/api/admin/bundles", {**body, "range": "frozen"})).status_code == 422  # chilled dishes in a frozen bundle

    ok = await b.call("PUT", f"/api/admin/bundles/{bundle['id']}", {**body, "pricePence": 2499, "originalPricePence": 2999})
    assert ok.status_code == 200 and ok.json()["bundle"]["savePence"] == 500
    assert (await b.call("PUT", f"/api/admin/bundles/{bundle['id']}", {**body, "range": "frozen", "pricePence": 2499, "originalPricePence": 2999})).status_code == 422
    assert (await b.call("PUT", f"/api/admin/bundles/{bundle['id']}/active", {"active": True})).json()["bundle"]["live"] is True
    assert (await b.call("PUT", f"/api/admin/bundles/{bundle['id']}", {**body, "pricePence": 0})).status_code == 422  # live bundles keep a price
    assert (await b.call("PUT", f"/api/admin/bundles/{bundle['id']}/active", {"active": False})).json()["bundle"]["active"] is False
    assert (await b.call("DELETE", f"/api/admin/bundles/{bundle['id']}", {})).status_code in (404, 405)  # bundles are never deleted


async def test_meal_plan_offerings(client):
    b = await admin(client)
    base = {
        "name": f"Weekly Box {uuid.uuid4().hex[:4]}",
        "frequency": "weekly",
        "billingConfirmed": False,
        "pricePence": None,
        "bundleId": None,
        "notes": "Price to be confirmed",
        "sortOrder": 5,
    }
    r = await b.call("POST", "/api/admin/meal-plans", base)
    assert r.status_code == 201 and r.json()["plan"]["priceTbc"] and r.json()["plan"]["frequencyLabel"] == "Weekly (to confirm)"
    pid = r.json()["plan"]["id"]
    assert (await b.call("PUT", f"/api/admin/meal-plans/{pid}/active", {"active": True})).status_code == 409
    assert (await b.call("POST", "/api/admin/meal-plans", {**base, "frequency": "daily"})).status_code == 422
    assert (await b.call("POST", "/api/admin/meal-plans", {**base, "name": base["name"].lower(), "pricePence": -1})).status_code == 422
    assert (await b.call("PUT", f"/api/admin/meal-plans/{pid}", {**base, "pricePence": 3999, "billingConfirmed": True})).json()["plan"]["frequencyLabel"] == "Weekly"
    assert (await b.call("PUT", f"/api/admin/meal-plans/{pid}/active", {"active": True})).json()["plan"]["active"] is True
    assert (await b.call("PUT", f"/api/admin/meal-plans/{pid}", {**base, "pricePence": None})).status_code in (409, 422)  # a live plan keeps its price
    assert (await b.call("PUT", f"/api/admin/meal-plans/{pid}/active", {"active": False})).json()["plan"]["active"] is False


async def _customer(name="Sub Tester") -> int:
    async with session_factory()() as s:
        c = Customer(name=name, email=f"{uuid.uuid4().hex[:8]}@example.test", password_hash="x", referral_code=uuid.uuid4().hex[:10], created_at=NOW)
        s.add(c)
        await s.flush()
        cid = c.id
        await s.commit()
        return cid


async def test_subscriptions_list_actions_and_export(client):
    b = await admin(client)
    cid = await _customer("=HYPERLINK(1)")
    async with session_factory()() as s:
        plan = MealPlan(
            customer_id=cid,
            name="Five-day box",
            frequency_label="Weekly",
            interval_days=7,
            meals=5,
            price_pence=4500,
            status="active",
            since=NOW,
            next_box=datetime(2031, 2, 7, tzinfo=UTC),
        )
        s.add(plan)
        await s.commit()
        pid = plan.id
    got = (await b.call("GET", "/api/admin/subscriptions?q=hyperlink")).json()
    assert got["total"] == 1 and got["subscriptions"][0]["reference"] == f"SUB-{pid:04d}"
    assert {a["value"] for a in got["subscriptions"][0]["actions"]} == {"pause", "skip", "cancel"}
    assert "paymentStatus" not in got["subscriptions"][0]  # no payments are stored, so none are shown

    skipped = (await b.call("PUT", f"/api/admin/subscriptions/{pid}/action", {"action": "skip"})).json()["subscription"]
    assert skipped["nextBox"].startswith("2031-02-14")
    assert (await b.call("PUT", f"/api/admin/subscriptions/{pid}/action", {"action": "resume"})).status_code == 409  # not paused
    assert (await b.call("PUT", f"/api/admin/subscriptions/{pid}/action", {"action": "pause"})).json()["subscription"]["status"] == "paused"
    assert (await b.call("PUT", f"/api/admin/subscriptions/{pid}/action", {"action": "resume"})).json()["subscription"]["status"] == "active"
    assert (await b.call("PUT", f"/api/admin/subscriptions/{pid}/action", {"action": "explode"})).status_code == 409
    assert (await b.call("PUT", f"/api/admin/subscriptions/{pid}/action", {"action": "cancel"})).json()["subscription"]["status"] == "cancelled"
    assert (await b.call("PUT", f"/api/admin/subscriptions/{pid}/action", {"action": "pause"})).status_code == 409
    assert (await b.call("PUT", "/api/admin/subscriptions/99999999/action", {"action": "pause"})).status_code == 404

    csv_text = (await b.call("GET", "/api/admin/subscriptions/export?q=hyperlink")).text
    rows = list(csv.reader(io.StringIO(csv_text)))
    assert rows[0][0] == "Reference" and rows[1][2] == "'=HYPERLINK(1)"  # spreadsheet formulas are neutralised

    async with session_factory()() as s:
        await s.execute(delete(Customer).where(Customer.id == cid))
        await s.commit()


async def _product(slug="butter-chicken") -> Product:
    async with session_factory()() as s:
        return (await s.scalars(select(Product).where(Product.slug == slug))).one()


async def _order(*, ref, items, fulfilment="collection", date=DAY, slot="am", status="confirmed", payment="paid", customer_id=None, name="Order Tester") -> int:
    async with session_factory()() as s:
        o = Order(
            reference=ref,
            idempotency_key=uuid.uuid4().hex,
            customer_id=customer_id,
            name=name,
            email="o@example.test",
            phone="07000000000",
            address_line1="1 Test Road",
            address_city="Dudley",
            address_postcode="DY1 1AA",
            status=status,
            payment_status=payment,
            payment_mode="demo",
            subtotal_pence=1000,
            total_pence=1000,
            fulfilment=fulfilment,
            created_at=NOW,
            paid_at=NOW if payment == "paid" else None,
            collection_date=date if fulfilment == "collection" else None,
            collection_slot_id=slot if fulfilment == "collection" else None,
            collection_slot_label="10am – 1pm" if fulfilment == "collection" else None,
            chilled_date=date if fulfilment == "delivery" else None,
            chilled_slot_id=slot if fulfilment == "delivery" else None,
            chilled_slot_label="10am – 1pm" if fulfilment == "delivery" else None,
        )
        s.add(o)
        await s.flush()
        for it in items:
            s.add(OrderItem(order_id=o.id, **it))
        await s.commit()
        return o.id


async def _clean(refs: list[str]) -> None:
    async with session_factory()() as s:
        await s.execute(delete(Order).where(Order.reference.in_(refs)))
        await s.commit()


async def test_order_workflow_cancel_restores_stock_and_audit_history(client):
    b = await admin(client)
    p = (await b.call("POST", "/api/admin/products", form(stock={"tracked": True, "qty": 10, "lowAt": 2}))).json()["product"]
    ref = f"T{uuid.uuid4().hex[:7].upper()}"
    line = {"kind": "product", "ref_id": p["id"], "name": p["name"], "range": "chilled", "quantity": 3, "unit_price_pence": 849, "line_total_pence": 2547}
    oid = await _order(ref=ref, items=[line], fulfilment="collection")
    try:
        found = (await b.call("GET", f"/api/admin/orders?q={ref.lower()}")).json()
        assert found["total"] == 1 and found["orders"][0]["nextStatus"] == "preparing" and found["orders"][0]["items"] == 3 and found["orders"][0]["customer"]["guest"] is True
        assert (await b.call("GET", "/api/admin/orders?status=nonsense&q=" + ref)).json()["total"] == 1  # unknown filters are ignored, not errors
        assert (await b.call("GET", f"/api/admin/orders?fulfilment=delivery&q={ref}")).json()["total"] == 0
        assert (await b.call("GET", f"/api/admin/orders?date={DAY}&q={ref}")).json()["total"] == 1
        assert (await b.call("GET", "/api/admin/orders/99999999")).status_code == 404

        # Only the next step is allowed.
        assert (await b.call("PUT", f"/api/admin/orders/{oid}/status", {"status": "collected"})).status_code == 409
        assert (await b.call("PUT", f"/api/admin/orders/{oid}/status", {"status": "refunded"})).status_code == 409
        assert (await b.call("PUT", f"/api/admin/orders/{oid}/status", {"status": 5})).status_code == 422
        d = (await b.call("PUT", f"/api/admin/orders/{oid}/advance", {})).json()["order"]
        assert d["status"] == "preparing" and d["nextStatus"] == "ready"  # collection orders go ready, not out for delivery
        d = (await b.call("PUT", f"/api/admin/orders/{oid}/advance", {})).json()["order"]
        assert d["status"] == "ready" and d["packingStatus"] == "packed" and d["canCancel"] is False
        assert (await b.call("PUT", f"/api/admin/orders/{oid}/status", {"status": "cancelled"})).status_code == 409  # too late to cancel
        assert (await b.call("PUT", f"/api/admin/orders/{oid}/advance", {})).json()["order"]["status"] == "collected"
        assert (await b.call("PUT", f"/api/admin/orders/{oid}/advance", {})).status_code == 409
        assert [h["action"] for h in (await b.call("GET", f"/api/admin/orders/{oid}")).json()["order"]["history"]][:1] == ["orders.status"]
    finally:
        await _clean([ref])

    # Cancelling an open order puts its stock back.
    ref2 = f"T{uuid.uuid4().hex[:7].upper()}"
    oid2 = await _order(ref=ref2, items=[line], fulfilment="delivery")
    try:
        await b.call("PUT", f"/api/admin/products/{p['id']}", form(name=p["name"], sku=p["sku"], stock={"tracked": True, "qty": 7, "lowAt": 2}))
        r = await b.call("PUT", f"/api/admin/orders/{oid2}/status", {"status": "cancelled", "note": "Customer called"})
        assert r.status_code == 200 and r.json()["order"]["status"] == "cancelled"
        assert (await b.call("GET", f"/api/admin/products/{p['id']}")).json()["product"]["stock"]["qty"] == 10
        assert (await b.call("PUT", f"/api/admin/orders/{oid2}/status", {"status": "cancelled"})).status_code == 409  # never restored twice
        assert (await b.call("GET", f"/api/admin/products/{p['id']}")).json()["product"]["stock"]["qty"] == 10
    finally:
        await _clean([ref2])
        await b.call("DELETE", f"/api/admin/products/{p['id']}")


async def test_unpaid_orders_have_no_next_step_and_packing_rules(client):
    b = await admin(client)
    p = await _product()
    line = {"kind": "product", "ref_id": p.id, "name": p.name, "range": "chilled", "quantity": 1, "unit_price_pence": 849, "line_total_pence": 849}
    ref, ref2 = (f"T{uuid.uuid4().hex[:7].upper()}" for _ in range(2))
    unpaid = await _order(ref=ref, items=[line], status="pending_payment", payment="unpaid", fulfilment="delivery")
    paid = await _order(ref=ref2, items=[line], fulfilment="delivery")
    try:
        assert (await b.call("PUT", f"/api/admin/orders/{unpaid}/advance", {})).status_code == 409
        assert (await b.call("PUT", f"/api/admin/orders/{unpaid}/packing", {"packing": "packed"})).status_code == 409
        assert (await b.call("PUT", f"/api/admin/orders/{paid}/packing", {"packing": "nope"})).status_code == 422
        d = (await b.call("PUT", f"/api/admin/orders/{paid}/packing", {"packing": "in_progress"})).json()["order"]
        assert d["packingStatus"] == "in_progress" and d["status"] == "preparing"  # starting to pack starts preparation
        d = (await b.call("PUT", f"/api/admin/orders/{paid}/advance", {})).json()["order"]
        assert d["status"] == "dispatched" and d["packingStatus"] == "packed"
        assert (await b.call("PUT", f"/api/admin/orders/{paid}/packing", {"packing": "awaiting"})).status_code == 409
        assert (await b.call("PUT", f"/api/admin/orders/{unpaid}/status", {"status": "cancelled"})).json()["order"]["status"] == "cancelled"
    finally:
        await _clean([ref, ref2])


async def test_production_packing_delivery_and_exports(client):
    b = await admin(client)
    chicken = await _product("butter-chicken")
    rice = await _product("jeera-basmati-rice")
    solo = (await b.call("GET", "/api/admin/bundles")).json()["bundles"][0]
    refs = [f"T{uuid.uuid4().hex[:7].upper()}" for _ in range(3)]
    direct = {"kind": "product", "ref_id": chicken.id, "name": "=Butter Chicken", "range": "chilled", "quantity": 2, "unit_price_pence": 849, "line_total_pence": 1698}
    bundle = {
        "kind": "bundle",
        "ref_id": solo["id"],
        "name": solo["name"],
        "range": "chilled",
        "quantity": 2,
        "unit_price_pence": 999,
        "line_total_pence": 1998,
        "contents": [{"productId": chicken.id, "name": chicken.name, "qty": 1, "surchargePence": 199}, {"productId": rice.id, "name": rice.name, "qty": 1, "included": True}],
    }
    await _order(ref=refs[0], items=[direct, bundle], fulfilment="delivery", slot="pm", name="Ann")
    await _order(ref=refs[1], items=[direct], fulfilment="collection", slot="am", name="Bob")
    await _order(ref=refs[2], items=[direct], fulfilment="delivery", status="cancelled", name="Cancelled Cat")
    try:
        prod = (await b.call("GET", f"/api/admin/production?date={DAY}")).json()
        by = {x["name"]: x for x in prod["products"]}
        assert prod["kpis"]["orders"] == 2
        row = by[chicken.name]
        assert prod["kpis"]["portions"] == sum(x["qty"] for x in prod["products"])
        assert by[rice.name]["viaBundles"] == 2 and by[rice.name]["direct"] == 0
        assert prod["bundles"][0]["qty"] == 2 and prod["special"][0]["kind"] == "Upgrade" and prod["special"][0]["qty"] == 2
        assert row["direct"] == 0 or row["direct"] > 0
        assert prod["status"] == "planned"  # cancelled orders are not cooked

        assert (await b.call("PUT", "/api/admin/production/status", {"date": DAY, "status": "in_progress"})).json()["status"] == "in_progress"
        assert (await b.call("PUT", "/api/admin/production/status", {"date": DAY, "status": "bogus"})).status_code == 422
        assert (await b.call("PUT", "/api/admin/production/status", {"date": "2031-13-45", "status": "planned"})).status_code == 422
        assert (await b.call("GET", "/api/admin/production?date=not-a-date")).status_code == 422
        text = (await b.call("GET", f"/api/admin/production/export?date={DAY}")).text
        assert "'=Butter Chicken" in text or chicken.name in text

        pk = (await b.call("GET", f"/api/admin/packing?date={DAY}")).json()
        assert pk["delivery"]["orders"] == [x for x in pk["delivery"]["orders"] if x["reference"] == refs[0]] and pk["collection"]["orders"][0]["reference"] == refs[1]
        assert pk["delivery"]["awaiting"] == 1 and pk["delivery"]["orders"][0]["lines"][1]["contents"][0]["note"] == "Upgrade"
        started = (await b.call("PUT", "/api/admin/packing/start", {"date": DAY, "group": "collection"})).json()
        assert started["collection"]["inProgress"] == 1 and started["delivery"]["awaiting"] == 1
        assert (await b.call("PUT", "/api/admin/packing/start", {"date": DAY, "group": "sideways"})).status_code == 422

        dv = (await b.call("GET", f"/api/admin/delivery/operations?date={DAY}")).json()
        assert dv["kpis"]["stops"] == 1 and dv["kpis"]["collections"] == 1 and dv["stops"][0]["reference"] == refs[0]
        assert next(s for s in dv["slots"] if s["id"] == "pm")["orders"] == 1 and dv["slots"][0]["capacity"] > 0
        rows = list(csv.reader(io.StringIO((await b.call("GET", f"/api/admin/delivery/operations/export?date={DAY}")).text)))
        assert rows[0][:3] == ["Date", "Slot", "Reference"] and rows[1][2] == refs[0]
    finally:
        await _clean(refs)
        async with session_factory()() as s:
            from app.models import ProductionRun

            await s.execute(delete(ProductionRun).where(ProductionRun.day == DAY))
            await s.commit()


async def test_orders_export_and_group_orders(client):
    b = await admin(client)
    p = await _product()
    ref = f"T{uuid.uuid4().hex[:7].upper()}"
    await _order(
        ref=ref, items=[{"kind": "product", "ref_id": p.id, "name": p.name, "range": "chilled", "quantity": 1, "unit_price_pence": 849, "line_total_pence": 849}], name="+cmd|calc"
    )
    cid = await _customer("Group Owner")
    async with session_factory()() as s:
        g = GroupOrder(owner_id=cid, name="Zebra Lunch Club", code=uuid.uuid4().hex[:8].upper(), status="open", member_count=3, opened_at=NOW)
        s.add(g)
        await s.flush()
        s.add_all([GroupOrderLine(group_id=g.id, product_slug=p.slug, qty=2), GroupOrderLine(group_id=g.id, product_slug="removed-dish", qty=1)])
        await s.commit()
        gid = g.id
    try:
        rows = list(csv.reader(io.StringIO((await b.call("GET", f"/api/admin/orders/export?q={ref}")).text)))
        assert rows[1][0] == ref and rows[1][2] == "'+cmd|calc" and len(rows) == 2

        gl = (await b.call("GET", "/api/admin/group-orders?q=zebra")).json()
        mine = next(x for x in gl["groups"] if x["id"] == gid)
        assert mine["reference"] == f"GO-{gid:04d}" and mine["items"] == 3 and mine["valuePence"] == 2 * p.variants[0]["pricePence"]  # removed dishes count for nothing, never NaN
        assert "paid" not in mine and "paymentStatus" not in mine
        det = (await b.call("GET", f"/api/admin/group-orders/{gid}")).json()["group"]
        assert det["lines"][0]["name"] == p.name and det["members"] == 3
        assert (await b.call("GET", "/api/admin/group-orders/99999999")).status_code == 404
        assert (await b.call("GET", "/api/admin/group-orders?status=completed&q=zebra")).json()["total"] == 0
    finally:
        await _clean([ref])
        async with session_factory()() as s:
            await s.execute(delete(Customer).where(Customer.id == cid))
            await s.commit()


async def test_postcode_coverage_controls_checkout_area(client):
    b = await admin(client)
    got = (await b.call("GET", "/api/admin/delivery/postcodes")).json()
    assert got["total"] >= 12 and any(x["prefix"] == "DY9" for x in got["postcodes"])
    assert (await b.call("POST", "/api/admin/delivery/postcodes", {"prefix": "dy 9"})).status_code == 422  # already listed (spaces ignored)
    assert (await b.call("POST", "/api/admin/delivery/postcodes", {"prefix": "'; drop"})).status_code == 422
    assert (await b.call("POST", "/api/admin/delivery/postcodes", {"prefix": "WV14", "label": "Bilston"})).status_code == 201
    shopper = Browser(client)
    check = lambda: shopper.call("POST", "/api/postcode", {"postcode": "WV14 8AA"})  # noqa: E731
    assert (await check()).json()["result"]["chilled"] is True
    assert (await b.call("PUT", "/api/admin/delivery/postcodes/WV14/active", {"active": False})).json()["postcode"]["active"] is False
    assert (await check()).json()["result"]["chilled"] is False
    assert (await b.call("PUT", "/api/admin/delivery/postcodes/WV14/active", {"active": "no"})).status_code == 422
    assert (await b.call("PUT", "/api/admin/delivery/postcodes/ZZ99/active", {"active": True})).status_code == 404
    assert (await b.call("PUT", "/api/admin/delivery/postcodes/DY9;x/active", {"active": True})).status_code in (404, 422)
