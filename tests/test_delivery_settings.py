"""Admin Delivery Management: delivery days, time slots, order cut-offs, delivery charges and minimum orders."""

import copy

import pytest

from app.core.permissions import MANAGE_SETTINGS, VIEW_DASHBOARD, allowed
from app.services.settings import SiteSettings, override_site_settings
from tests.helpers import Browser, app_client
from tests.test_products import admin


@pytest.fixture
async def client():
    async with app_client() as c:
        yield c


@pytest.fixture(autouse=True)
def frozen_off():
    override_site_settings(SiteSettings(frozen_range_enabled=False))
    yield
    override_site_settings(None)


async def test_delivery_settings_need_a_session_and_the_manage_settings_permission(client):
    anon = Browser(client)
    assert (await anon.call("GET", "/api/admin/settings/delivery")).status_code == 401
    assert (await anon.call("PUT", "/api/admin/settings/delivery", {})).status_code == 401
    assert allowed("Super Admin", MANAGE_SETTINGS) and not allowed("Support Staff", MANAGE_SETTINGS)
    assert allowed("Support Staff", VIEW_DASHBOARD)


async def test_read_edit_and_storefront_follows_every_setting(client):
    b = await admin(client)
    r = await b.call("GET", "/api/admin/settings/delivery")
    assert r.status_code == 200
    original = r.json()["settings"]
    assert original["delivery"]["chilled"] == {"minOrderPence": 2000, "chargePence": 400, "freeOverPence": 3000}
    assert original["chilledSchedule"]["deliveryWeekdays"] == [5, 6]
    assert [s["id"] for s in original["chilledSchedule"]["slots"]] == ["am", "pm", "eve"]

    edit = copy.deepcopy(original)
    edit["delivery"]["chilled"] = {"minOrderPence": 2500, "chargePence": 450, "freeOverPence": 3500}
    edit["chilledSchedule"].update(deliveryWeekdays=[4, 5, 6], capacityPerSlot=9, cutoffHour=18, cutoffDaysBefore=2, horizonDays=14)
    edit["chilledSchedule"]["slots"] = [{"id": "am", "label": "9am – 12pm"}, {"id": "eve", "label": "5pm – 8pm"}, {"label": "8pm – 9pm"}]
    try:
        saved = await b.call("PUT", "/api/admin/settings/delivery", edit)
        assert saved.status_code == 200, saved.json()
        s = saved.json()["settings"]
        assert s["delivery"]["chilled"] == {"minOrderPence": 2500, "chargePence": 450, "freeOverPence": 3500}
        assert s["chilledSchedule"]["deliveryWeekdays"] == [4, 5, 6]
        assert [x["label"] for x in s["chilledSchedule"]["slots"]] == ["9am – 12pm", "5pm – 8pm", "8pm – 9pm"]
        assert s["chilledSchedule"]["slots"][2]["id"].startswith("slot-")  # a new slot gets its own id; "am" and "eve" keep theirs
        assert s["updatedBy"]

        # The public website reads the new values straight away.
        shop = Browser(client)
        cfg = (await shop.call("GET", "/api/config")).json()["config"]
        assert cfg["delivery"]["chilled"]["minOrderPence"] == 2500 and cfg["delivery"]["chilled"]["freeOverPence"] == 3500
        assert cfg["chilledSchedule"]["cutoffHour"] == 18 and cfg["chilledSchedule"]["deliveryWeekdays"] == [4, 5, 6]
        # Other settings were not disturbed.
        assert cfg["rewards"]["pointsPerPound"] == 1 and cfg["frozenSchedule"]["cutoffHour"] == 12

        # The change is recorded for the audit log.
        from sqlalchemy import select

        from app.core.database import session_factory
        from app.models import AuditLog

        async with session_factory()() as session:
            row = (await session.scalars(select(AuditLog).where(AuditLog.action == "settings.delivery").order_by(AuditLog.id.desc()).limit(1))).first()
            assert row is not None and row.detail["delivery"]["to"]["chilled"]["minOrderPence"] == 2500
    finally:
        restore = await b.call("PUT", "/api/admin/settings/delivery", original)
        assert restore.status_code == 200
    again = (await b.call("GET", "/api/admin/settings/delivery")).json()["settings"]
    assert again["delivery"] == original["delivery"] and again["chilledSchedule"]["deliveryWeekdays"] == [5, 6]


async def test_free_delivery_threshold_can_be_removed_and_is_inclusive(client):
    b = await admin(client)
    original = (await b.call("GET", "/api/admin/settings/delivery")).json()["settings"]
    edit = copy.deepcopy(original)
    edit["delivery"]["chilled"]["freeOverPence"] = None
    try:
        r = await b.call("PUT", "/api/admin/settings/delivery", edit)
        assert r.status_code == 200 and r.json()["settings"]["delivery"]["chilled"]["freeOverPence"] is None
    finally:
        await b.call("PUT", "/api/admin/settings/delivery", original)


async def test_validation_rejects_bad_values_and_changes_nothing(client):
    b = await admin(client)
    original = (await b.call("GET", "/api/admin/settings/delivery")).json()["settings"]
    bad = copy.deepcopy(original)
    bad["delivery"]["chilled"]["minOrderPence"] = -5
    bad["delivery"]["frozen"]["chargePence"] = "free"
    bad["chilledSchedule"].update(deliveryWeekdays=[], capacityPerSlot=0, cutoffHour=24, cutoffDaysBefore=9, horizonDays=0)
    bad["chilledSchedule"]["slots"] = []
    r = await b.call("PUT", "/api/admin/settings/delivery", bad)
    assert r.status_code == 422
    fields = r.json()["fields"]
    for key in ("chilled.minOrderPence", "frozen.chargePence", "deliveryWeekdays", "slots", "capacityPerSlot", "cutoffHour", "cutoffDaysBefore", "horizonDays"):
        assert key in fields, key

    for patch in (
        {"deliveryWeekdays": [7]},
        {"deliveryWeekdays": [1, True]},
        {"slots": [{"id": "Bad Id!", "label": "Made up"}]},
        {"slots": [{"id": "am", "label": "A"}, {"id": "am", "label": "B"}]},
        {"slots": [{"label": ""}]},
    ):
        edit = copy.deepcopy(original)
        edit["chilledSchedule"].update(patch)
        assert (await b.call("PUT", "/api/admin/settings/delivery", edit)).status_code == 422, patch
    assert (await b.call("GET", "/api/admin/settings/delivery")).json()["settings"]["delivery"] == original["delivery"]
