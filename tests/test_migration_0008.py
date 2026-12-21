"""Migration 0008: corrects an existing catalogue, and leaves an already-correct database completely untouched."""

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


async def _rerun_0008() -> None:
    # Alembic's async env needs its own event loop, so it runs in a worker thread.
    await asyncio.to_thread(command.stamp, _cfg(), "0007")
    await asyncio.to_thread(command.upgrade, _cfg(), "0008")  # this test is about 0008; later migrations have their own tests


async def _snapshot(conn: asyncpg.Connection) -> list:
    products = await conn.fetch("SELECT * FROM products ORDER BY id")
    bundles = await conn.fetch("SELECT * FROM bundles ORDER BY id")
    promos = await conn.fetch("SELECT * FROM promo_codes ORDER BY code")
    return [[tuple(r.values()) for r in rows] for rows in (products, bundles, promos)]


async def test_0008_fixes_a_live_like_database_and_is_a_no_op_the_second_time():
    conn = await asyncpg.connect(PG_URL)
    try:
        # Put the database back into the state the live site is reported to be in.
        await conn.execute(
            "INSERT INTO promo_codes(code, kind, value, min_spend_pence, description, active) VALUES ('WELCOME10','percent',10,2500,'10% off your order',true) ON CONFLICT (code) DO UPDATE SET active = true"
        )
        await conn.execute("""UPDATE products SET variants = jsonb_set(variants, '{0,label}', '"Pack · 500g"'::jsonb), servings = 'Serves 1' WHERE category = 'drinks'""")
        await conn.execute("UPDATE products SET servings = 'Serves 1–2' WHERE category IN ('chicken','lamb','vegetarian')")
        await conn.execute("""UPDATE products SET dietary = '["vegetarian"]'::jsonb WHERE slug = 'qeema-naan'""")
        await conn.execute(
            "UPDATE bundles SET config = replace(replace(config::text, 'Choose Your Curries', 'Pick Your Chicken Curries'), 'Choose Your Curry', 'Pick Your Chicken Curry')::jsonb"
        )
        await conn.execute(
            "UPDATE bundles SET description = 'Pick any 1 chicken curry, 1 rice, 1 naan and 1 artisan dessert — or upgrade to British Lamb for +£1.99' WHERE slug = 'solo-supper'"
        )
        others_before = {
            r["slug"]: [st["title"] for st in json.loads(r["c"])["steps"][1:]]
            for r in await conn.fetch("SELECT slug, config::text AS c FROM bundles WHERE slug IN ('solo-supper', 'dinner-for-two', 'family-table')")
        }
        keep_before = await conn.fetch(
            "SELECT slug, price_pence, servings, active FROM (SELECT slug, (variants->0->>'pricePence')::int AS price_pence, servings, active FROM products) t WHERE slug IN (SELECT slug FROM products WHERE category NOT IN ('drinks','chicken','lamb','vegetarian')) ORDER BY slug"
        )

        await _rerun_0008()

        assert await conn.fetchval("SELECT count(*) FROM products WHERE category = 'drinks' AND (COALESCE(variants #>> '{0,label}', '') <> '' OR servings <> '')") == 0
        assert await conn.fetchval("SELECT count(*) FROM products WHERE category IN ('chicken','lamb','vegetarian') AND servings <> ''") == 0
        assert json.loads(await conn.fetchval("SELECT dietary::text FROM products WHERE slug = 'qeema-naan'")) == []
        assert await conn.fetchval("SELECT active FROM promo_codes WHERE code = 'WELCOME10'") is False
        for slug, title in (("solo-supper", "Choose Your Curry"), ("dinner-for-two", "Choose Your Curries"), ("family-table", "Choose Your Curries")):
            cfg = json.loads(await conn.fetchval("SELECT config::text FROM bundles WHERE slug = $1", slug))
            assert cfg["steps"][0]["title"] == title
            # 0008 renames the curry step only; every other step keeps the title it had (the structure itself changed in 0019).
            assert [s["title"] for s in cfg["steps"][1:]] == others_before[slug]
        assert "Pick any 1 curry," in await conn.fetchval("SELECT description FROM bundles WHERE slug = 'solo-supper'")
        # Sides, desserts and accompaniments keep their "Serves" text and prices; bundles keep their "serves".
        keep_after = await conn.fetch(
            "SELECT slug, price_pence, servings, active FROM (SELECT slug, (variants->0->>'pricePence')::int AS price_pence, servings, active FROM products) t WHERE slug IN (SELECT slug FROM products WHERE category NOT IN ('drinks','chicken','lamb','vegetarian')) ORDER BY slug"
        )
        assert keep_before == keep_after
        assert await conn.fetchval("SELECT serves FROM bundles WHERE slug = 'solo-supper'") == "Serves 1"

        # Second run: nothing differs, so nothing is written (not even updated_at).
        snap = await _snapshot(conn)
        await _rerun_0008()
        assert await _snapshot(conn) == snap
        assert await conn.fetchval("SELECT version_num FROM alembic_version") == "0008"
    finally:
        await conn.close()
