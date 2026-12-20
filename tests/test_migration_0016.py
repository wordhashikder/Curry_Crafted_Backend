"""Migration 0016: approved dish-name spellings change only names that still hold the old seeded text."""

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

OLD_NEW = {
    "tarka-dal": ("Tarka Daal", "Tarka Dal"),
    "saag-bhaji-fritters": ("Saag Bhajee Fritters", "Saag Bhaji Fritters"),
    "saag-bhaji-curry": ("Saag Bhajee Curry", "Saag Bhaji Curry"),
    "matar-paneer": ("Mattar Paneer", "Matar Paneer"),
    "kahari-chicken-tikka": ("Kahari Chicken Tikka", "Karahi Chicken Tikka"),
    "seekh-kabab": ("Sheek Kebabs", "Seekh Kebabs"),
    "apple-and-passion-fruit": ("Apple and Passion Fruit", "J2O Apple & Passion Fruit"),
}


def _cfg() -> Config:
    cfg = Config(os.path.join(ROOT, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(ROOT, "alembic"))
    return cfg


def test_seed_file_uses_the_approved_names():
    with open(SEED, encoding="utf-8") as fh:
        products = {p["slug"]: p["name"] for p in json.load(fh)["products"]}
    for slug, (_old, new) in OLD_NEW.items():
        assert products[slug] == new
    assert "Sheek" not in open(SEED, encoding="utf-8").read()


async def test_0016_renames_only_names_that_still_hold_the_old_text():
    conn = await asyncpg.connect(PG_URL)
    try:
        saved = await conn.fetch("SELECT slug, name, image_alt FROM products WHERE slug = ANY($1::text[])", list(OLD_NEW))
        bundles = await conn.fetch("SELECT id, config::text AS c FROM bundles ORDER BY id")
        for slug, (old, _new) in OLD_NEW.items():
            await conn.execute("UPDATE products SET name = $1, image_alt = $2 WHERE slug = $3", old, old, slug)
        await conn.execute("UPDATE products SET name = 'Our Own Dal' WHERE slug = 'tarka-dal'")  # edited in the admin
        await conn.execute("UPDATE bundles SET config = $1::jsonb WHERE id = $2", json.dumps({"addons": [{"title": "Add Sheek Kebabs"}]}), bundles[0]["id"])

        await asyncio.to_thread(command.stamp, _cfg(), "0015")
        await asyncio.to_thread(command.upgrade, _cfg(), "0016")

        for slug, (_old, new) in OLD_NEW.items():
            name, alt = await conn.fetchrow("SELECT name, image_alt FROM products WHERE slug = $1", slug)
            if slug == "tarka-dal":
                assert name == "Our Own Dal"  # kept
            else:
                assert (name, alt) == (new, new)
        assert "Add Seekh Kebabs" in await conn.fetchval("SELECT config::text FROM bundles WHERE id = $1", bundles[0]["id"])
        assert await conn.fetchval("SELECT version_num FROM alembic_version") == "0016"

        for row in saved:
            await conn.execute("UPDATE products SET name = $1, image_alt = $2 WHERE slug = $3", row["name"], row["image_alt"], row["slug"])
        for b in bundles:
            await conn.execute("UPDATE bundles SET config = $1::jsonb WHERE id = $2", b["c"], b["id"])
    finally:
        await conn.close()
