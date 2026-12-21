"""Migration 0017: storage and heating wording, and the three products outside the approved range.

Each step changes a value only while it still holds the exact text this project seeded; the seven desserts are never touched.
"""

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

_spec = importlib.util.spec_from_file_location("m0017", os.path.join(ROOT, "alembic", "versions", "20261220_0017_storage_heating_and_range.py"))
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)  # type: ignore[union-attr]

DESSERT_STORAGE = "Keep frozen at -18°C or below. Put straight into the freezer when your delivery arrives."


def _cfg() -> Config:
    cfg = Config(os.path.join(ROOT, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(ROOT, "alembic"))
    return cfg


def _seed() -> list[dict]:
    with open(SEED, encoding="utf-8") as fh:
        return json.load(fh)["products"]


def test_seed_has_the_agreed_wording_and_62_active_products():
    products = _seed()
    assert sum(1 for p in products if p["active"]) == 62  # 64 less the two ice creams hidden in 0019
    for slug in m.DEACTIVATE_SLUGS:
        assert next(p for p in products if p["slug"] == slug)["active"] is False

    for p in products:
        if p["category"] == "desserts":
            assert "frozen" in (p["storage"] + " ".join(p["preparation"])).lower()  # their own content stays
            continue
        if p["category"] == "drinks":
            assert p["preparation"] == []
        else:
            assert p["storage"] == m.STORAGE_NEW or p["storage"].startswith("Keep refrigerated at 0–5°C")
        text = (p["storage"] + " " + " ".join(p["preparation"])).lower()
        for banned in ("froz", "freez", "-18", "defrost", "rice: microwave", "190°c", "180°c", "800w", "oven", "hob"):
            assert banned not in text, (p["slug"], banned)
        if p["category"] in m.CURRY_CATEGORIES:
            assert p["preparation"] == m.CURRY_PREP_NEW
        if p["slug"] in m.NAAN_SLUGS:
            assert p["preparation"] == m.NAAN_INSTRUCTIONS
        if p["slug"] in m.PACK_SLUGS:
            assert p["preparation"] == m.PACK_INSTRUCTIONS


async def test_0017_updates_only_untouched_seeded_text_and_never_the_desserts():
    conn = await asyncpg.connect(PG_URL)
    try:
        saved = await conn.fetch("SELECT slug, storage, preparation::text AS prep, active FROM products")
        slugs = {r["slug"] for r in saved}
        sample_curry = "butter-chicken" if "butter-chicken" in slugs else None
        assert sample_curry
        # Put the shared test database back to the text that was live before this step.
        await conn.execute("UPDATE products SET storage = $1 WHERE category NOT IN ('desserts','drinks')", m.STORAGE_OLD)
        await conn.execute("UPDATE products SET preparation = $1::jsonb WHERE category IN ('chicken','lamb','vegetarian')", json.dumps(m.CURRY_PREP_OLD))
        await conn.execute("UPDATE products SET preparation = $1::jsonb WHERE slug = ANY($2::text[])", json.dumps(m.SIDE_PREP_OLD_A), ["butter-naan", "onion-bhajis"])
        await conn.execute(
            "UPDATE products SET preparation = $1::jsonb WHERE slug = ANY($2::text[])", json.dumps(m.SIDE_PREP_OLD_B), ["garlic-naan", "basmati-rice", "chicken-pakora"]
        )
        await conn.execute("UPDATE products SET active = true WHERE slug = ANY($1::text[])", list(m.DEACTIVATE_SLUGS))
        # Edited in the admin: must survive.
        await conn.execute("UPDATE products SET storage = 'Our own storage line' WHERE slug = 'chicken-korma'")
        await conn.execute("UPDATE products SET preparation = '[\"Our own steps\"]'::jsonb WHERE slug = 'chicken-jalfrezi'")
        desserts_before = await conn.fetch("SELECT slug, storage, preparation::text AS prep FROM products WHERE category = 'desserts' ORDER BY slug")

        await asyncio.to_thread(command.stamp, _cfg(), "0016")
        await asyncio.to_thread(command.upgrade, _cfg(), "0017")

        row = await conn.fetchrow("SELECT storage, preparation::text AS prep FROM products WHERE slug = 'butter-chicken'")
        assert row["storage"] == m.STORAGE_NEW and json.loads(row["prep"]) == m.CURRY_PREP_NEW
        assert await conn.fetchval("SELECT storage FROM products WHERE slug = 'chicken-korma'") == "Our own storage line"
        assert json.loads(await conn.fetchval("SELECT preparation::text FROM products WHERE slug = 'chicken-jalfrezi'")) == ["Our own steps"]
        for slug in ("butter-naan", "garlic-naan"):
            assert json.loads(await conn.fetchval("SELECT preparation::text FROM products WHERE slug = $1", slug)) == m.NAAN_INSTRUCTIONS
        for slug in ("onion-bhajis", "basmati-rice", "chicken-pakora"):
            assert json.loads(await conn.fetchval("SELECT preparation::text FROM products WHERE slug = $1", slug)) == m.PACK_INSTRUCTIONS
        for slug in m.DEACTIVATE_SLUGS:
            assert await conn.fetchval("SELECT active FROM products WHERE slug = $1", slug) is False
        assert await conn.fetchval("SELECT count(*) FROM products WHERE active AND slug = ANY($1::text[])", list(m.DEACTIVATE_SLUGS)) == 0
        desserts_after = await conn.fetch("SELECT slug, storage, preparation::text AS prep FROM products WHERE category = 'desserts' ORDER BY slug")
        assert [tuple(r) for r in desserts_before] == [tuple(r) for r in desserts_after]
        assert await conn.fetchval("SELECT version_num FROM alembic_version") == "0017"

        # Running the same step again changes nothing.
        before = await conn.fetch("SELECT slug, storage, preparation::text AS prep, active FROM products ORDER BY slug")
        await asyncio.to_thread(command.downgrade, _cfg(), "0016")
        await asyncio.to_thread(command.upgrade, _cfg(), "0017")
        after = await conn.fetch("SELECT slug, storage, preparation::text AS prep, active FROM products ORDER BY slug")
        assert [tuple(r) for r in before] == [tuple(r) for r in after]

        for r in saved:
            await conn.execute("UPDATE products SET storage = $1, preparation = $2::jsonb, active = $3 WHERE slug = $4", r["storage"], r["prep"], r["active"], r["slug"])
    finally:
        await conn.close()
