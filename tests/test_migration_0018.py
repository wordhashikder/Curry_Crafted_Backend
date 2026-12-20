"""Migration 0018: seeded serving sizes are cleared; text edited in the admin is kept; bundles are untouched."""

import asyncio
import importlib.util
import json
import os

import asyncpg
from alembic.config import Config

from alembic import command
from tests.conftest import TEST_URL

PG_URL = TEST_URL.replace("postgresql+asyncpg://", "postgresql://", 1)
ROOT = os.path.join(os.path.dirname(__file__), "..")
SEED = os.path.join(ROOT, "app", "seed", "data", "seed.json")

_spec = importlib.util.spec_from_file_location("m0018", os.path.join(ROOT, "alembic", "versions", "20261220_0018_remove_serving_sizes.py"))
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)  # type: ignore[union-attr]


def _cfg() -> Config:
    cfg = Config(os.path.join(ROOT, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(ROOT, "alembic"))
    return cfg


def test_seed_products_carry_no_serving_size():
    with open(SEED, encoding="utf-8") as fh:
        assert all(p["servings"] == "" for p in json.load(fh)["products"])


async def test_0018_clears_only_the_seeded_serving_texts():
    conn = await asyncpg.connect(PG_URL)
    try:
        saved = await conn.fetch("SELECT slug, servings FROM products")
        bundles = await conn.fetch("SELECT id, serves FROM bundles ORDER BY id")
        await conn.execute("UPDATE products SET servings = 'Serves 2–3' WHERE category = 'sides'")
        await conn.execute("UPDATE products SET servings = 'Serves 4' WHERE category = 'desserts'")
        await conn.execute("UPDATE products SET servings = 'Feeds the whole family' WHERE slug = 'garlic-naan'")  # typed in the admin

        await asyncio.to_thread(command.stamp, _cfg(), "0017")
        await asyncio.to_thread(command.upgrade, _cfg(), "0018")

        assert await conn.fetchval("SELECT count(*) FROM products WHERE servings = ANY($1::text[])", list(m.SEEDED_SERVINGS)) == 0
        assert await conn.fetchval("SELECT servings FROM products WHERE slug = 'garlic-naan'") == "Feeds the whole family"
        assert await conn.fetchval("SELECT count(*) FROM products WHERE servings <> ''") == 1
        assert [r["serves"] for r in await conn.fetch("SELECT serves FROM bundles ORDER BY id")] == [b["serves"] for b in bundles]
        assert await conn.fetchval("SELECT version_num FROM alembic_version") == "0018"

        for r in saved:
            await conn.execute("UPDATE products SET servings = $1 WHERE slug = $2", r["servings"], r["slug"])
    finally:
        await conn.close()
