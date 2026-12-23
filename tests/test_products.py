"""Admin Products module: permissions, CRUD, validation, activate / deactivate, delete, export, images, stock,
and that every change shows on the public storefront API."""

import csv
import io
import uuid

import pytest

from app.core import ratelimit
from app.services.settings import SiteSettings, override_site_settings
from tests.helpers import Browser, app_client

EMAIL = "zade@currycraft.com"
INITIAL = "test-initial-password"
NEW = "a-much-longer-passphrase"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
CLOUD_URL = "https://res.cloudinary.com/demo/image/upload/v1/curry-crafted/products/abc.png"


@pytest.fixture
async def client():
    async with app_client() as c:
        yield c


@pytest.fixture(autouse=True)
def frozen_off():
    override_site_settings(SiteSettings(frozen_range_enabled=False))
    yield
    override_site_settings(None)


async def admin(client) -> Browser:
    """Signs in as the Super Admin, whichever password the earlier test files left it with."""
    ratelimit.reset()
    await _unlock()
    b = Browser(client)
    r = await b.call("POST", "/api/admin/auth/login", {"email": EMAIL, "password": NEW})
    if r.status_code != 200:
        r = await b.call("POST", "/api/admin/auth/login", {"email": EMAIL, "password": INITIAL})
        assert r.status_code == 200, r.json()
        ok = await b.call("POST", "/api/admin/auth/password", {"currentPassword": INITIAL, "newPassword": NEW, "confirmPassword": NEW})
        assert ok.status_code == 200
    return b


def form(**over) -> dict:
    body = {
        "name": f"Test Curry {uuid.uuid4().hex[:6]}",
        "sku": "",
        "category": "chicken",
        "range": "chilled",
        "price": 8.49,
        "portion": "1 portion (400g)",
        "spiceLevel": 1,
        "status": "published",
        "availability": "available",
        "dietary": "Gluten-free",
        "featured": True,
        "bestseller": True,
        "shortDescription": "A test dish.",
        "description": "A longer description of the test dish.",
        "image": CLOUD_URL,
        "imageAlt": "Test curry in a bowl",
        "gallery": [CLOUD_URL.replace("abc", "g1")],
        "ingredients": "Chicken, **cream (milk)**, spices.",
        "allergens": "Milk, Mustard",
        "storage": "Keep refrigerated below 5°C.",
        "reheat": "Microwave 3 minutes.\nStir and heat 1 more minute.",
        "related": "Butter Chicken",
        "addons": "",
        "stock": {"tracked": False, "qty": 0, "lowAt": 5},
        "active": True,
    }
    body.update(over)
    return body


async def public_products(client) -> dict[str, dict]:
    return {p["slug"]: p for p in (await Browser(client).call("GET", "/api/catalog/products")).json()["products"]}


async def test_products_need_a_session_and_permission(client):
    anon = Browser(client)
    for method, path, body in [
        ("GET", "/api/admin/products", None),
        ("GET", "/api/admin/products/export", None),
        ("GET", "/api/admin/products/1", None),
        ("POST", "/api/admin/products", form()),
        ("PUT", "/api/admin/products/1", form()),
        ("PUT", "/api/admin/products/1/active", {"active": False}),
        ("DELETE", "/api/admin/products/1", None),
    ]:
        assert (await anon.call(method, path, body)).status_code == 401, (method, path)
    r = await client.post("/api/v1/admin/products/images", files={"file": ("a.png", PNG, "image/png")})
    assert r.status_code == 401

    from app.core.permissions import DELETE_PRODUCTS, MANAGE_PRODUCTS, allowed

    assert allowed("Product Manager", MANAGE_PRODUCTS) and not allowed("Product Manager", DELETE_PRODUCTS)
    assert not allowed("Support Staff", MANAGE_PRODUCTS)


async def test_list_filters_and_options(client):
    b = await admin(client)
    r = (await b.call("GET", "/api/admin/products")).json()
    assert r["total"] == len(r["products"]) >= 70
    assert {c["value"] for c in r["options"]["categories"]} >= {"chicken", "lamb", "desserts", "drinks"}
    assert [x["value"] for x in r["options"]["ranges"]] == ["chilled", "frozen", "both"]
    first = r["products"][0]
    for k in ("sku", "categoryLabel", "pricePence", "portion", "spiceLabel", "statusLabel", "active", "availability", "stock", "website", "imageAlt"):
        assert k in first
    assert all(p["sku"].startswith("CC-") for p in r["products"])  # backfilled by the migration
    lamb = (await b.call("GET", "/api/admin/products?category=lamb&range=both")).json()["products"]
    assert lamb and all(p["category"] == "lamb" and p["range"] == "both" for p in lamb)
    off = (await b.call("GET", "/api/admin/products?status=deactivated")).json()["products"]
    assert off and all(not p["active"] for p in off)
    hit = (await b.call("GET", "/api/admin/products?q=butter%20chick")).json()["products"]
    assert [p["name"] for p in hit] == ["Butter Chicken"]
    # Both products remain live on Chilled while Frozen is off; Frozen-only products are flagged hidden.
    both_active = (await b.call("GET", "/api/admin/products?range=both&status=active")).json()["products"]
    assert both_active and all(p["website"]["live"] is True for p in both_active)
    f_res = await b.call("POST", "/api/admin/products", form(name="Frozen Only Test Dish", range="frozen"))
    assert f_res.status_code == 201 and f_res.json()["product"]["website"] == {"live": False, "reason": "Frozen range is switched off"}
    await b.call("DELETE", f"/api/admin/products/{f_res.json()['product']['id']}")


async def test_create_edit_and_storefront_reflects_it(client):
    b = await admin(client)
    body = form()
    r = await b.call("POST", "/api/admin/products", body)
    assert r.status_code == 201, r.json()
    p = r.json()["product"]
    assert p["sku"].startswith("CC-CHI-") and p["slug"].startswith("test-curry-")
    assert p["pricePence"] == 849 and p["spiceLabel"] == "Medium" and p["dietary"] == ["Gluten-free"]
    assert p["allergens"] == ["Milk", "Mustard"] and p["related"][0]["name"] == "Butter Chicken"
    assert p["image"] == CLOUD_URL and p["gallery"] == [CLOUD_URL.replace("abc", "g1")] and p["website"]["live"] is True

    live = (await public_products(client))[p["slug"]]
    assert live["pricePence"] == 849 and live["available"] is True and live["featured"] is True and live["bestseller"] is True
    assert live["gallery"][0] == CLOUD_URL and live["preparation"] == ["Microwave 3 minutes.", "Stir and heat 1 more minute."]
    assert live["imageAlt"] == "Test curry in a bowl"
    for removed_food in ("allergens", "mayContain", "allergenNotes", "ingredients", "nutrition"):
        assert removed_food not in live
    assert live["related"] == [p["related"][0]["id"]]
    for removed in ("origin", "shelfLife", "flavour", "servingSuggestions", "pairing", "chefTips"):
        assert removed not in live and removed not in p
    assert (await b.call("GET", f"/api/admin/products/{p['id']}")).json()["product"]["name"] == body["name"]

    # Edit: new price, unavailable -> still listed on the website but not purchasable.
    edited = await b.call("PUT", f"/api/admin/products/{p['id']}", form(name=body["name"], sku=p["sku"], price="9.95", availability="unavailable", dietary="Vegan"))
    assert edited.status_code == 200, edited.json()
    assert edited.json()["product"]["dietary"] == ["Vegan"] and edited.json()["product"]["slug"] == p["slug"]
    live = (await public_products(client))[p["slug"]]
    assert live["pricePence"] == 995 and live["available"] is False and set(live["dietary"]) == {"vegan", "vegetarian"}

    # Back to draft -> gone from the website and its search.
    await b.call("PUT", f"/api/admin/products/{p['id']}", form(name=body["name"], sku=p["sku"], status="draft"))
    assert p["slug"] not in await public_products(client)
    assert (await Browser(client).call("GET", f"/api/search?q={body['name'].replace(' ', '%20')}")).json()["total"] == 0

    logs = await _audit_actions()
    assert "products.create" in logs and "products.update" in logs


async def test_validation_messages(client):
    b = await admin(client)
    r = await b.call("POST", "/api/admin/products", form(name="", category="pizza", price=-1, allergens="Milk, Unicorn", related="No Such Dish", image="http://evil.example/x.png"))
    assert r.status_code == 422
    fields = r.json()["fields"]
    assert {"name", "category", "price", "allergens", "related", "image"} <= set(fields)
    assert "Unicorn" in fields["allergens"]
    # Publishing needs a cover image, its alt text and the ingredients.
    r = await b.call("POST", "/api/admin/products", form(image="", gallery=[], imageAlt="", ingredients=""))
    assert r.status_code == 422 and {"image", "imageAlt", "ingredients"} <= set(r.json()["fields"])
    # Switching the website display on needs the ingredients even for a draft.
    r = await b.call("POST", "/api/admin/products", form(status="draft", ingredients="", foodInfoVerified=True))
    assert r.status_code == 422 and "ingredients" in r.json()["fields"]
    # A draft can be saved without them.
    r = await b.call("POST", "/api/admin/products", form(status="draft", image="", gallery=[], imageAlt="", ingredients="", price=0))
    assert r.status_code == 201
    # Duplicate name / SKU.
    dup = await b.call("POST", "/api/admin/products", form(name="Butter Chicken"))
    assert dup.status_code == 422 and "name" in dup.json()["fields"]
    sku = (await b.call("GET", "/api/admin/products?q=butter%20chicken")).json()["products"][0]["sku"]
    dup = await b.call("POST", "/api/admin/products", form(sku=sku))
    assert dup.status_code == 422 and "sku" in dup.json()["fields"]
    assert (await b.call("GET", "/api/admin/products/999999")).status_code == 404
    assert (await b.call("PUT", "/api/admin/products/1/active", {"active": "no"})).status_code == 422


async def test_deactivate_activate_and_delete(client):
    b = await admin(client)
    p = (await b.call("POST", "/api/admin/products", form())).json()["product"]
    other = (await b.call("POST", "/api/admin/products", form(related=p["name"], addons=p["name"]))).json()["product"]
    assert other["addons"][0]["id"] == p["id"]

    r = await b.call("PUT", f"/api/admin/products/{p['id']}/active", {"active": False})
    assert r.status_code == 200 and r.json()["product"]["active"] is False and r.json()["product"]["website"]["reason"] == "Deactivated"
    assert p["slug"] not in await public_products(client)
    r = await b.call("PUT", f"/api/admin/products/{p['id']}/active", {"active": True})
    assert r.json()["product"]["active"] is True and p["slug"] in await public_products(client)

    # Deleting is permanent, removes it from other products' relations, and the seed never brings it back.
    r = await b.call("DELETE", f"/api/admin/products/{p['id']}")
    assert r.status_code == 200 and r.json()["deleted"]["name"] == p["name"]
    assert (await b.call("GET", f"/api/admin/products/{p['id']}")).status_code == 404
    assert p["slug"] not in await public_products(client)
    again = (await b.call("GET", f"/api/admin/products/{other['id']}")).json()["product"]
    assert again["related"] == [] and again["addons"] == []
    assert (await b.call("DELETE", f"/api/admin/products/{p['id']}")).status_code == 404

    # A seed catalogue product deleted in the admin stays deleted after the start-up seed runs again.
    seeded = (await b.call("GET", "/api/admin/products?q=vanilla%20ice%20cream")).json()["products"][0]
    assert (await b.call("DELETE", f"/api/admin/products/{seeded['id']}")).status_code == 200
    from app.core.database import dispose_engine
    from app.seed.__main__ import seed

    added = await seed()
    await dispose_engine()
    assert added["products"] == 0
    assert not (await b.call("GET", "/api/admin/products?q=vanilla%20ice%20cream")).json()["products"]
    logs = await _audit_actions()
    assert {"products.deactivate", "products.activate", "products.delete"} <= set(logs)


async def test_export_csv(client):
    b = await admin(client)
    r = await b.call("GET", "/api/admin/products/export?category=lamb")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(r.text.lstrip("﻿"))))
    assert rows[0][:3] == ["ID", "SKU", "Product"] and len(rows) > 2
    assert all(row[4] == "Lamb" for row in rows[1:])
    # Spreadsheet formulas are neutralised.
    (await b.call("POST", "/api/admin/products", form(name="=HYPERLINK(1)", status="draft"))).json()
    r = await b.call("GET", "/api/admin/products/export?q=hyperlink")
    assert "'=HYPERLINK(1)" in r.text


async def test_image_upload(client, monkeypatch):
    b = await admin(client)
    jar = {"cookie": "; ".join(f"{k}={v}" for k, v in b.jar.items())}
    r = await client.post("/api/v1/admin/products/images", files={"file": ("x.txt", b"not an image", "text/plain")}, headers=jar)
    assert r.status_code == 415
    r = await client.post("/api/v1/admin/products/images", files={"file": ("a.png", PNG, "image/png")}, headers=jar)
    assert r.status_code == 503 and "CLOUDINARY_URL" in r.json()["error"]  # blank in tests
    mp4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32
    assert (await client.post("/api/v1/admin/products/images", files={"file": ("a.mp4", mp4, "video/mp4")}, headers=jar)).status_code == 415

    from app.services import media

    seen = {}

    def fake_upload(data, mime, folder=None, public_id=None):
        seen["folder"], seen["bytes"] = folder, data
        return {"public_id": "curry-crafted/products/abc", "secure_url": CLOUD_URL, "resource_type": "image", "format": "png", "bytes": len(data), "width": 1, "height": 1}

    monkeypatch.setattr(media, "upload", fake_upload)
    r = await client.post("/api/v1/admin/products/images", files={"file": ("a.png", PNG, "image/png")}, headers=jar)
    assert r.status_code == 201 and r.json()["image"]["url"] == CLOUD_URL
    assert seen == {"folder": "products", "bytes": PNG}  # the original bytes, unchanged
    # Cross-site uploads are refused.
    evil = await client.post("/api/v1/admin/products/images", files={"file": ("a.png", PNG, "image/png")}, headers={**jar, "origin": "https://evil.example"})
    assert evil.status_code == 403


async def test_stock_tracking_limits_and_deducts(client):
    from tests.test_storefront import CUSTOMER, first_bookable, key, line

    b = await admin(client)
    p = (await b.call("POST", "/api/admin/products", form(stock={"tracked": True, "qty": 3, "lowAt": 2}))).json()["product"]
    assert p["stock"] == {"tracked": True, "qty": 3, "lowAt": 2, "low": False}
    shopper = Browser(client)
    live = (await public_products(client))[p["slug"]]
    assert live["maxPerOrder"] == 3

    quote = (await shopper.call("POST", "/api/cart/quote", {"lines": [line(live, 5)], "fulfilment": "collection"})).json()["quote"]
    assert quote["lines"][0]["qty"] == 3 and quote["lines"][0]["issue"] == "Only 3 left in stock."

    lines = [line(live, 2)]
    quote = (await shopper.call("POST", "/api/cart/quote", {"lines": lines, "fulfilment": "collection"})).json()["quote"]
    slot = await first_bookable(shopper, 1)
    order = {
        "customer": CUSTOMER,
        "fulfilment": "collection",
        "lines": lines,
        "collectionDate": slot["date"],
        "collectionSlotId": slot["slotId"],
        "expectedTotalPence": quote["totalPence"],
    }
    assert (await shopper.call("POST", "/api/checkout", {**order, "idempotencyKey": key()})).status_code == 200
    after = (await b.call("GET", f"/api/admin/products/{p['id']}")).json()["product"]
    assert after["stock"]["qty"] == 1 and after["stock"]["low"] is True

    # Only one left: a second order for two is refused and nothing is taken.
    refused = await shopper.call("POST", "/api/checkout", {**order, "idempotencyKey": key()})
    assert refused.status_code == 409
    assert (await b.call("GET", f"/api/admin/products/{p['id']}")).json()["product"]["stock"]["qty"] == 1

    await b.call("PUT", f"/api/admin/products/{p['id']}", form(name=p["name"], sku=p["sku"], stock={"tracked": True, "qty": 0, "lowAt": 2}))
    assert (await public_products(client))[p["slug"]]["available"] is False


async def _audit_actions() -> list[str]:
    from sqlalchemy import select

    from app.core.database import dispose_engine, session_factory
    from app.models import AuditLog

    async with session_factory()() as s:
        rows = list((await s.scalars(select(AuditLog.action))).all())
    await dispose_engine()
    return rows


async def _unlock() -> None:
    """test_admin.py ends by locking the account on purpose; start from a clean slate."""
    from sqlalchemy import update

    from app.core.database import dispose_engine, session_factory
    from app.models import Staff

    async with session_factory()() as s:
        await s.execute(update(Staff).values(locked_until=None, failed_logins=0))
        await s.commit()
    await dispose_engine()


async def test_pack_size_default_applies_to_curries_only_never_to_drinks(client):
    """Leaving the portion empty gives a curry the standard 500g pack, but never gives a drink (or anything else) one."""
    b = await admin(client)
    created: list[int] = []
    try:
        for category, expected in (("chicken", "Pack · 500g"), ("lamb", "Pack · 500g"), ("vegetarian", "Pack · 500g"), ("drinks", ""), ("desserts", ""), ("sides", "")):
            r = await b.call("POST", "/api/admin/products", form(category=category, portion="", dietary="Not applicable" if category == "drinks" else "Gluten-free"))
            assert r.status_code == 201, (category, r.json())
            p = r.json()["product"]
            created.append(p["id"])
            assert p["portion"] == expected, category
            live = (await public_products(client))[p["slug"]]
            assert (live["variants"][0]["label"] or "") == expected, category
        # Saving an existing drink with an empty portion keeps it empty (this is what used to bring "Pack · 500g" back).
        drink_id = created[3]
        r = await b.call("PUT", f"/api/admin/products/{drink_id}", form(category="drinks", portion="", name="Edited Test Drink"))
        assert r.status_code == 200 and r.json()["product"]["portion"] == ""
    finally:
        for pid in created:
            await b.call("DELETE", f"/api/admin/products/{pid}")


async def test_food_information_reaches_the_website_only_when_staff_switch_it_on(client):
    """Ingredients and allergens are saved either way, but only a product staff have checked and switched on sends them to the website."""
    b = await admin(client)
    r = await b.call(
        "POST", "/api/admin/products", form(name="Food info curry", allergens="Milk, Gluten, Soya", mayContain="Nuts, Sesame", allergenNotes="Made in a kitchen that handles nuts.")
    )
    assert r.status_code == 201, r.json()
    created = r.json()["product"]
    assert created["foodInfoVerified"] is False
    assert "foodInformation" not in (await public_products(client))[created["slug"]]

    on = await b.call(
        "PUT",
        f"/api/admin/products/{created['id']}",
        form(
            name="Food info curry",
            sku=created["sku"],
            allergens="Milk, Gluten, Soya",
            mayContain="Nuts, Sesame",
            allergenNotes="Made in a kitchen that handles nuts.",
            foodInfoVerified=True,
        ),
    )
    assert on.status_code == 200, on.json()
    assert on.json()["product"]["foodInfoVerified"] is True
    info = (await public_products(client))[created["slug"]]["foodInformation"]
    assert info == {
        "ingredients": "Chicken, **cream (milk)**, spices.",
        "contains": ["Milk", "Cereals containing gluten", "Soybeans"],
        "mayContain": ["Nuts", "Sesame seeds"],
        "notes": "Made in a kitchen that handles nuts.",
    }

    # A save that does not mention the switch leaves it alone; switching off removes the information again.
    again = await b.call("PUT", f"/api/admin/products/{created['id']}", form(name="Food info curry", sku=created["sku"], allergens="Milk, Gluten, Soya"))
    assert again.json()["product"]["foodInfoVerified"] is True
    off = await b.call("PUT", f"/api/admin/products/{created['id']}", form(name="Food info curry", sku=created["sku"], allergens="Milk, Gluten, Soya", foodInfoVerified=False))
    assert off.json()["product"]["foodInfoVerified"] is False
    assert "foodInformation" not in (await public_products(client))[created["slug"]]
