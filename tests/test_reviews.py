"""Customer reviews: the admin Reviews module, the homepage on/off switch and the public feed."""

import pytest
from sqlalchemy import delete

from app.core import ratelimit
from app.core.database import session_factory
from app.models import OrderReview, SiteSetting
from app.services.reviews import HOMEPAGE_REVIEWS_KEY, display_name
from tests.helpers import Browser, app_client
from tests.test_products import admin


@pytest.fixture
async def client():
    async with app_client() as c:
        yield c


@pytest.fixture(autouse=True)
async def clean_reviews():
    """Reviews and the switch live in the database shared by the whole test run: leave them as found."""

    async def wipe():
        async with session_factory()() as s:
            await s.execute(delete(OrderReview))
            await s.execute(delete(SiteSetting).where(SiteSetting.key == HOMEPAGE_REVIEWS_KEY))
            await s.commit()

    await wipe()
    yield
    await wipe()


async def customer(client) -> Browser:
    b = Browser(client)
    assert (await b.call("POST", "/api/auth/login", {"email": "demo@currycrafted.test", "password": "Curry1234!"})).status_code == 200
    return b


async def submit(b: Browser, reference: str = "CC-24798", rating: int = 5, headline: str = "Lovely", reflections: str = "Rich and well balanced.") -> None:
    r = await b.call("POST", f"/api/account/reviews/{reference}", {"rating": rating, "headline": headline, "reflections": reflections})
    assert r.status_code == 200, r.json()


def test_display_name_never_shows_a_full_name():
    assert display_name("Sarah Khan") == "Sarah K."
    assert display_name("  Anne   Marie  van der berg ") == "Anne B."
    assert display_name("Prince") == "Prince"
    assert display_name("   ") == "A customer"


async def test_everything_needs_the_right_session(client):
    anon = Browser(client)
    for method, path, body in [("GET", "/api/admin/reviews", None), ("PUT", "/api/admin/reviews/1/status", {"status": "approved"}), ("PUT", "/api/admin/reviews/homepage", {"enabled": True})]:
        assert (await anon.call(method, path, body)).status_code == 401
    shopper = await customer(client)
    assert (await shopper.call("GET", "/api/admin/reviews")).status_code == 401  # a customer is not staff


async def test_the_public_feed_is_empty_while_the_switch_is_off(client):
    shopper = await customer(client)
    await submit(shopper)
    staff = await admin(client)
    review = (await staff.call("GET", "/api/admin/reviews")).json()["reviews"][0]
    assert (await staff.call("PUT", f"/api/admin/reviews/{review['id']}/status", {"status": "approved"})).status_code == 200
    feed = (await Browser(client).call("GET", "/api/reviews")).json()
    assert feed == {"enabled": False, "reviews": [], "summary": {"count": 0, "average": 0}}


async def test_review_pipeline_from_customer_to_website(client):
    shopper = await customer(client)
    await submit(shopper, rating=4, headline="Great", reflections="Would order again.")
    staff = await admin(client)

    listing = (await staff.call("GET", "/api/admin/reviews")).json()
    assert listing["homepage"]["enabled"] is False
    assert listing["counts"] == {"pending": 1, "approved": 0, "rejected": 0}
    review = listing["reviews"][0]
    assert review["status"] == "pending" and review["orderReference"] == "CC-24798" and review["moderatedBy"] is None
    assert review["shownAs"] == display_name(review["customerName"]) and review["shownAs"] != review["customerName"]

    approved = (await staff.call("PUT", f"/api/admin/reviews/{review['id']}/status", {"status": "approved"})).json()["review"]
    assert approved["status"] == "approved" and approved["moderatedBy"] and approved["moderatedAt"]

    switched = await staff.call("PUT", "/api/admin/reviews/homepage", {"enabled": True})
    assert switched.status_code == 200 and switched.json()["homepage"]["enabled"] is True and switched.json()["homepage"]["updatedBy"]
    feed = (await Browser(client).call("GET", "/api/reviews")).json()
    assert feed["enabled"] is True and feed["summary"] == {"count": 1, "average": 4}
    shown = feed["reviews"][0]
    assert set(shown) == {"rating", "headline", "reflections", "name", "createdAt"}  # no email, no order reference, no full name
    assert shown["name"] == review["shownAs"] and shown["headline"] == "Great"

    # Rejecting, or sending back to pending, takes it off the website straight away.
    for status in ("rejected", "pending"):
        r = (await staff.call("PUT", f"/api/admin/reviews/{review['id']}/status", {"status": status})).json()["review"]
        assert r["status"] == status
        assert (await Browser(client).call("GET", "/api/reviews")).json()["reviews"] == []
    assert r["moderatedBy"] is None and r["moderatedAt"] is None

    # Turning the switch off hides even approved reviews.
    await staff.call("PUT", f"/api/admin/reviews/{review['id']}/status", {"status": "approved"})
    await staff.call("PUT", "/api/admin/reviews/homepage", {"enabled": False})
    assert (await Browser(client).call("GET", "/api/reviews")).json()["enabled"] is False


async def test_filters_search_and_validation(client):
    shopper = await customer(client)
    await submit(shopper, headline="Spicy and bright", reflections="Loved the heat.")
    staff = await admin(client)
    review_id = (await staff.call("GET", "/api/admin/reviews")).json()["reviews"][0]["id"]
    await staff.call("PUT", f"/api/admin/reviews/{review_id}/status", {"status": "rejected"})

    assert (await staff.call("GET", "/api/admin/reviews?status=pending")).json()["total"] == 0
    assert (await staff.call("GET", "/api/admin/reviews?status=rejected")).json()["total"] == 1
    assert (await staff.call("GET", "/api/admin/reviews?q=SPICY")).json()["total"] == 1
    assert (await staff.call("GET", "/api/admin/reviews?q=CC-24798")).json()["total"] == 1
    assert (await staff.call("GET", "/api/admin/reviews?q=100%25")).json()["total"] == 0  # % is searched literally
    assert (await staff.call("GET", "/api/admin/reviews?page=99")).json()["page"] == 1

    assert (await staff.call("PUT", f"/api/admin/reviews/{review_id}/status", {"status": "published"})).status_code == 422
    assert (await staff.call("PUT", f"/api/admin/reviews/{review_id}/status", {})).status_code == 422
    assert (await staff.call("PUT", "/api/admin/reviews/999999/status", {"status": "approved"})).status_code == 404
    assert (await staff.call("PUT", "/api/admin/reviews/homepage", {"enabled": "yes"})).status_code == 422
    assert (await staff.call("GET", "/api/admin/reviews/0/status")).status_code in (404, 405, 422)
    ratelimit.reset()
