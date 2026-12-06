"""Plans, reviews, notifications, group orders and the Order updates switch (now real backend data)."""

import pytest

from tests.helpers import Browser, app_client


@pytest.fixture
async def demo():
    async with app_client() as c:
        b = Browser(c)
        assert (await b.call("POST", "/api/auth/login", {"email": "demo@currycrafted.test", "password": "Curry1234!"})).status_code == 200
        yield b


async def test_plans_actions(demo):
    plans = (await demo.call("GET", "/api/account/plans")).json()["plans"]
    assert [p["name"] for p in plans] == ["Seven-Day Plan", "Fortnightly Restock"]
    active, paused = plans
    skipped = (await demo.call("POST", f"/api/account/plans/{active['id']}", {"action": "skip"})).json()["plan"]
    assert skipped["nextBox"] > active["nextBox"]
    assert (await demo.call("POST", f"/api/account/plans/{active['id']}", {"action": "pause"})).json()["plan"]["status"] == "paused"
    assert (await demo.call("POST", f"/api/account/plans/{active['id']}", {"action": "skip"})).status_code == 409
    assert (await demo.call("POST", f"/api/account/plans/{active['id']}", {"action": "resume"})).json()["plan"]["status"] == "active"
    assert (await demo.call("POST", f"/api/account/plans/{paused['id']}", {"action": "explode"})).status_code == 400


async def test_plans_are_private(demo):
    plan_id = (await demo.call("GET", "/api/account/plans")).json()["plans"][0]["id"]
    async with app_client() as c:
        other = Browser(c)
        await other.call(
            "POST",
            "/api/auth/register",
            {"name": "Other Person", "email": "other-plan@example.test", "phone": "07700 900111", "password": "longenough1", "confirmPassword": "longenough1"},
        )
        assert (await other.call("GET", "/api/account/plans")).json()["plans"] == []
        assert (await other.call("POST", f"/api/account/plans/{plan_id}", {"action": "cancel"})).status_code == 404
        assert (await other.call("POST", "/api/account/reviews/CC-24798", {"rating": 5})).status_code == 404


async def test_reviews(demo):
    assert (await demo.call("POST", "/api/account/reviews/CC-24798", {"rating": 0})).status_code == 422
    r = await demo.call("POST", "/api/account/reviews/CC-24798", {"rating": 5, "headline": "Lovely", "reflections": "Rich and well balanced."})
    assert r.status_code == 200 and r.json()["review"]["rating"] == 5
    assert (await demo.call("POST", "/api/account/reviews/CC-24798", {"rating": 4})).status_code == 409
    reviews = (await demo.call("GET", "/api/account/reviews")).json()["reviews"]
    assert reviews["CC-24798"]["headline"] == "Lovely"


async def test_notifications(demo):
    data = (await demo.call("GET", "/api/account/notifications")).json()
    assert data["unread"] == 3 and any("renews" in n["title"] for n in data["notifications"])
    first = data["notifications"][0]
    after = (await demo.call("POST", "/api/account/notifications/read", {"ids": [first["id"]]})).json()
    assert after["unread"] == data["unread"] - 1
    assert (await demo.call("POST", "/api/account/notifications/read", {})).json()["unread"] == 0


async def test_group_orders_and_order_updates(demo):
    g = (await demo.call("GET", "/api/account/group-orders")).json()
    assert g["open"]["name"] == "Khanas club" and [m["name"] for m in g["open"]["members"]] == ["Imran", "Sumon"]
    assert [s["name"] for s in g["saved"]] == ["Khanas club", "Friday curry club", "Office lunch — Solent"]
    assert all(s["totalPence"] == sum(d["qty"] * d["pricePence"] for d in s["dishes"]) for s in g["saved"])
    assert (await demo.call("POST", "/api/account/order-updates", {"orderUpdates": False})).json() == {"orderUpdates": False}
    assert (await demo.call("GET", "/api/account/order-updates")).json() == {"orderUpdates": False}
