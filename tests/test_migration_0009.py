"""Migration 0009: four-level spice scale and the standard curry reheating instructions."""

import asyncio
import json
import os

import asyncpg
from alembic.config import Config

from alembic import command
from tests.conftest import TEST_URL

PG_URL = TEST_URL.replace("postgresql+asyncpg://", "postgresql://", 1)
ROOT = os.path.join(os.path.dirname(__file__), "..")
OLD_CURRY_STEPS = ["Microwave (800W): pierce the film, heat for 3 minutes, stir, then heat for a further 1–2 minutes."]


def _cfg() -> Config:
    cfg = Config(os.path.join(ROOT, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(ROOT, "alembic"))
    return cfg


async def test_0009_remaps_spice_words_and_rewrites_only_curry_instructions():
    conn = await asyncpg.connect(PG_URL)
    try:
        # Take a snapshot of the current (new-scale) catalogue, then put the database back to the old scale
        # (0 Mild, 1 Gentle Heat, 2 Medium, 3 Hot) with old curry instructions. The migration should bring it back
        # to exactly this snapshot, so the shared test database is left as it was found.
        snapshot = await conn.fetch("SELECT slug, spice_level, preparation::text AS prep, category FROM products ORDER BY slug")
        await conn.execute("UPDATE products SET spice_level = CASE spice_level WHEN 1 THEN 2 WHEN 2 THEN 3 ELSE spice_level END")
        await conn.execute("UPDATE products SET spice_level = 1 WHERE slug = 'paneer-makhani'")  # one Gentle Heat dish
        await conn.execute("UPDATE products SET preparation = $1::jsonb WHERE category IN ('chicken','lamb','vegetarian')", json.dumps(OLD_CURRY_STEPS))
        untouched = await conn.fetch("SELECT slug, preparation::text FROM products WHERE category NOT IN ('chicken','lamb','vegetarian') ORDER BY slug")

        await asyncio.to_thread(command.stamp, _cfg(), "0008")
        await asyncio.to_thread(command.upgrade, _cfg(), "0009")

        # Mild stays Mild; Gentle Heat becomes Medium (provisional); Medium stays Medium; Hot moves down to 2.
        after = await conn.fetch("SELECT slug, spice_level, preparation::text AS prep, category FROM products ORDER BY slug")
        assert [(r["slug"], r["spice_level"]) for r in after] == [(r["slug"], r["spice_level"]) for r in snapshot]

        steps = json.loads(await conn.fetchval("SELECT preparation::text FROM products WHERE slug = 'butter-chicken'"))
        assert steps[0].startswith("Important: Always ensure your meal is piping hot throughout before serving")
        assert [s.split(":")[0] for s in steps[1:]] == ["Microwave", "Oven", "Hob"]
        assert await conn.fetchval("SELECT count(DISTINCT preparation::text) FROM products WHERE category IN ('chicken','lamb','vegetarian')") == 1

        # Sides, accompaniments, desserts and drinks keep their own instructions.
        kept = await conn.fetch("SELECT slug, preparation::text FROM products WHERE category NOT IN ('chicken','lamb','vegetarian') ORDER BY slug")
        assert [tuple(r.values()) for r in kept] == [tuple(r.values()) for r in untouched]
        assert await conn.fetchval("SELECT version_num FROM alembic_version") == "0009"
    finally:
        await conn.close()
