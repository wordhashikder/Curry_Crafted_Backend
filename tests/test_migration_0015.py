"""Migration 0015: chilled storage and preparation text, description wording and bundle wording.

Each step must change a value only while it still holds the exact old seeded text, so edits made in the admin survive.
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
SEED = os.path.join(ROOT, "app", "seed", "data", "seed.json")

OLD_FROZEN = "Keep frozen at -18°C or below. Put straight into the freezer when your delivery arrives. If the product has defrosted, keep it refrigerated, use within 24 hours and do not refreeze."
OLD_HOME_FREEZE = "Keep refrigerated at 5°C or below and eat by the use-by date on the pack. Once opened, consume within 24 hours. Suitable for home freezing: freeze on the day of delivery and use within one month. Defrost fully in the fridge before reheating."
NEW_CHILLED = "Keep refrigerated at 0–5°C and use by the date on your pack. Once opened, consume within 24 hours."


def _cfg() -> Config:
    cfg = Config(os.path.join(ROOT, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(ROOT, "alembic"))
    return cfg


def test_seed_file_has_no_frozen_wording_on_chilled_dishes():
    with open(SEED, encoding="utf-8") as fh:
        products = json.load(fh)["products"]
    for p in products:
        if p["category"] == "desserts":
            continue
        assert "frozen" not in p["storage"].lower() and "freez" not in p["storage"].lower(), p["slug"]
        assert "Cook from frozen." not in p["preparation"], p["slug"]
    assert "yogurt" not in json.dumps(products)
    assert "500g pack" not in next(p for p in products if p["slug"] == "vegetable-samosas")["shortDescription"]


async def test_0015_changes_only_values_that_still_hold_the_old_text():
    conn = await asyncpg.connect(PG_URL)
    try:
        products = await conn.fetch("SELECT slug, category, storage, preparation::text AS prep, short_description, description FROM products ORDER BY slug")
        bundles = await conn.fetch("SELECT id, description, config::text AS c FROM bundles ORDER BY id")

        by_cat = {}
        for p in products:
            by_cat.setdefault(p["category"], []).append(p["slug"])
        savoury_frozen, savoury_home, hand_edited = by_cat["chicken"][0], by_cat["chicken"][1], by_cat["lamb"][0]
        dessert = by_cat["desserts"][0]
        side = by_cat["sides"][0]

        await conn.execute("UPDATE products SET storage = $1 WHERE slug = $2", OLD_FROZEN, savoury_frozen)
        await conn.execute("UPDATE products SET storage = $1 WHERE slug = $2", OLD_HOME_FREEZE, savoury_home)
        await conn.execute("UPDATE products SET storage = $1 WHERE slug = $2", "Keep cold. Eat within 2 days of delivery.", hand_edited)
        await conn.execute("UPDATE products SET storage = $1, preparation = $2::jsonb WHERE slug = $3", OLD_FROZEN, json.dumps(["Defrost for 2 hours."]), dessert)
        await conn.execute("UPDATE products SET preparation = $1::jsonb WHERE slug = $2", json.dumps(["Cook from frozen.", "Oven: 190°C fan for 10 minutes."]), side)
        await conn.execute(
            "UPDATE products SET short_description = $1, description = $1 WHERE slug = 'chicken-biryani'", "Tender Chicken Tikka cooked in rice with onions and spices."
        )
        await conn.execute("UPDATE products SET short_description = $1, description = $1 WHERE slug = 'mint-raita'", "A hand-edited mint sauce description with yogurt.")
        await conn.execute(
            "UPDATE bundles SET description = $1, config = $2::jsonb WHERE id = $3",
            "2 Mint Sauce Pots included — plus pick 2 rices and 2 Packs Poppadoms",
            json.dumps({"steps": [{"title": "Pick Your Rices", "subtitle": "Choose 2 rices"}]}),
            bundles[0]["id"],
        )

        await asyncio.to_thread(command.stamp, _cfg(), "0014")
        await asyncio.to_thread(command.upgrade, _cfg(), "0015")

        async def storage(slug: str) -> str:
            return await conn.fetchval("SELECT storage FROM products WHERE slug = $1", slug)

        assert await storage(savoury_frozen) == NEW_CHILLED
        assert await storage(savoury_home) == NEW_CHILLED
        assert await storage(hand_edited) == "Keep cold. Eat within 2 days of delivery."  # edited in the admin: kept
        assert await storage(dessert) == OLD_FROZEN  # desserts are left for the client to decide
        assert json.loads(await conn.fetchval("SELECT preparation::text FROM products WHERE slug = $1", dessert)) == ["Defrost for 2 hours."]
        assert json.loads(await conn.fetchval("SELECT preparation::text FROM products WHERE slug = $1", side)) == ["Oven: 190°C fan for 10 minutes."]

        assert await conn.fetchval("SELECT short_description FROM products WHERE slug = 'chicken-biryani'") == "Tender chicken tikka cooked in rice with onions and spices."
        assert await conn.fetchval("SELECT description FROM products WHERE slug = 'chicken-biryani'") == "Tender chicken tikka cooked in rice with onions and spices."
        assert await conn.fetchval("SELECT short_description FROM products WHERE slug = 'mint-raita'") == "A hand-edited mint sauce description with yogurt."

        row = await conn.fetchrow("SELECT description, config::text AS c FROM bundles WHERE id = $1", bundles[0]["id"])
        assert row["description"] == "2 Mint Sauce Pots included, plus pick 2 rice portions and 2 Packs of Poppadoms"
        assert 'Pick Your Rice"' in row["c"] and "Choose 2 rice portions" in row["c"] and "—" not in row["c"]
        assert await conn.fetchval("SELECT version_num FROM alembic_version") == "0015"

        # Running the same step again changes nothing.
        before = await conn.fetch("SELECT slug, storage, preparation::text AS prep, short_description, description FROM products ORDER BY slug")
        await asyncio.to_thread(command.downgrade, _cfg(), "0014")
        await asyncio.to_thread(command.upgrade, _cfg(), "0015")
        after = await conn.fetch("SELECT slug, storage, preparation::text AS prep, short_description, description FROM products ORDER BY slug")
        assert [tuple(r) for r in before] == [tuple(r) for r in after]

        # Put the shared test database back exactly as it was found.
        for p in products:
            await conn.execute(
                "UPDATE products SET storage = $1, preparation = $2::jsonb, short_description = $3, description = $4 WHERE slug = $5",
                p["storage"],
                p["prep"],
                p["short_description"],
                p["description"],
                p["slug"],
            )
        for b in bundles:
            await conn.execute("UPDATE bundles SET description = $1, config = $2::jsonb WHERE id = $3", b["description"], b["c"], b["id"])
    finally:
        await conn.close()
