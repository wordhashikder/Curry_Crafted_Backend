"""Migration 0014: wrong 500g labels, placeholder contact details and the "British Lamb" wording.

Each step must change a value only while it still holds the exact old text, so edits made in the admin dashboard survive.
"""

import asyncio
import json
import os

import asyncpg
from alembic.config import Config

from alembic import command
from tests.conftest import TEST_URL

PG_URL = TEST_URL.replace("postgresql+asyncpg://", "postgresql://", 1)
ROOT = os.path.join(os.path.dirname(__file__), "..")


def _cfg() -> Config:
    cfg = Config(os.path.join(ROOT, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(ROOT, "alembic"))
    return cfg


async def test_0014_fixes_only_values_that_still_hold_the_old_text():
    conn = await asyncpg.connect(PG_URL)
    try:
        # Snapshot the (already corrected) test data, then put the old values back.
        products = await conn.fetch("SELECT slug, category, variants::text AS v FROM products ORDER BY slug")
        config_before = json.loads(await conn.fetchval("SELECT value::text FROM site_settings WHERE key = 'store_config'"))
        bundles = await conn.fetch("SELECT id, description, config::text AS c FROM bundles ORDER BY id")

        non_curry = await conn.fetchrow("SELECT slug, variants::text AS v FROM products WHERE active AND category = 'sides' ORDER BY slug LIMIT 1")
        curry = await conn.fetchrow("SELECT slug, variants::text AS v FROM products WHERE active AND category = 'chicken' ORDER BY slug LIMIT 1")
        for row in (non_curry, curry):
            old = json.loads(row["v"])
            old[0]["label"] = "Pack · 500g"
            await conn.execute("UPDATE products SET variants = $1::jsonb WHERE slug = $2", json.dumps(old), row["slug"])
        # A non-curry whose label somebody has already set by hand must be left alone.
        hand_set = await conn.fetchrow("SELECT slug, variants::text AS v FROM products WHERE active AND category = 'desserts' ORDER BY slug LIMIT 1")
        edited = json.loads(hand_set["v"])
        edited[0]["label"] = "Tub · 120g"
        await conn.execute("UPDATE products SET variants = $1::jsonb WHERE slug = $2", json.dumps(edited), hand_set["slug"])

        old_config = {**config_before, "contact": {**config_before["contact"], "email": "hello@currycrafted.example", "phone": "01384 000111"}}
        await conn.execute("UPDATE site_settings SET value = $1::jsonb WHERE key = 'store_config'", json.dumps(old_config))
        first = bundles[0]
        await conn.execute("UPDATE bundles SET description = $1 WHERE id = $2", "Pick any curry, or upgrade to British Lamb for +£1.99", first["id"])
        await conn.execute("UPDATE bundles SET config = $1::jsonb WHERE id = $2", json.dumps({"steps": [{"subtitle": "Choose 1 curry, or upgrade to British Lamb for +£1.99"}]}), first["id"])

        await asyncio.to_thread(command.stamp, _cfg(), "0013")
        await asyncio.to_thread(command.upgrade, _cfg(), "0014")

        after_non_curry = json.loads(await conn.fetchval("SELECT variants::text FROM products WHERE slug = $1", non_curry["slug"]))
        after_curry = json.loads(await conn.fetchval("SELECT variants::text FROM products WHERE slug = $1", curry["slug"]))
        after_hand_set = json.loads(await conn.fetchval("SELECT variants::text FROM products WHERE slug = $1", hand_set["slug"]))
        assert after_non_curry[0]["label"] == ""  # wrong 500g removed, nothing invented
        assert after_non_curry[0]["pricePence"] == json.loads(non_curry["v"])[0]["pricePence"]
        assert after_curry[0]["label"] == "Pack · 500g"  # curries keep their 500g pack
        assert after_hand_set[0]["label"] == "Tub · 120g"  # a hand-set label is never overwritten

        config_after = json.loads(await conn.fetchval("SELECT value::text FROM site_settings WHERE key = 'store_config'"))
        assert config_after["contact"]["email"] == "info@currycrafted.co.uk"
        assert config_after["contact"]["phone"] == "01384 000111"  # already edited in the admin: kept
        assert {k: v for k, v in config_after.items() if k != "contact"} == {k: v for k, v in config_before.items() if k != "contact"}

        row = await conn.fetchrow("SELECT description, config::text AS c FROM bundles WHERE id = $1", first["id"])
        assert "British" not in row["description"] and "upgrade to lamb for +£1.99" in row["description"]
        assert "British" not in row["c"] and "upgrade to lamb for +£1.99" in row["c"]

        assert await conn.fetchval("SELECT version_num FROM alembic_version") == "0014"

        # Put the shared test database back exactly as it was found.
        for p in products:
            await conn.execute("UPDATE products SET variants = $1::jsonb WHERE slug = $2", p["v"], p["slug"])
        await conn.execute("UPDATE site_settings SET value = $1::jsonb WHERE key = 'store_config'", json.dumps(config_before))
        for b in bundles:
            await conn.execute("UPDATE bundles SET description = $1, config = $2::jsonb WHERE id = $3", b["description"], b["c"], b["id"])
    finally:
        await conn.close()
