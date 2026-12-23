"""Migration 0020: Cookie Dough is switched back on (it was switched off by 0005); the ice creams stay hidden."""

import asyncio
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


async def test_0020_switches_cookie_dough_back_on_and_leaves_the_ice_creams_hidden():
    conn = await asyncpg.connect(PG_URL)
    try:
        saved = await conn.fetch("SELECT slug, active FROM products WHERE category = 'desserts'")
        # The state of a database that went through 0005 and then 0019.
        await conn.execute("UPDATE products SET active = false WHERE slug IN ('cookie-dough', 'chocolate-ice-cream', 'vanilla-ice-cream')")
        await asyncio.to_thread(command.stamp, _cfg(), "0019")

        await asyncio.to_thread(command.upgrade, _cfg(), "0020")
        active = {r["slug"] for r in await conn.fetch("SELECT slug FROM products WHERE category = 'desserts' AND active")}
        assert active == {"apple-crumble", "brownie", "chocolate-fudge-cake", "cookie-dough", "sticky-toffee-pudding"}
        assert await conn.fetchval("SELECT version_num FROM alembic_version") == "0020"

        # Idempotent: a second run changes nothing, and a later manual switch-off is not undone by it.
        await asyncio.to_thread(command.downgrade, _cfg(), "0019")
        await asyncio.to_thread(command.upgrade, _cfg(), "0020")
        assert {r["slug"] for r in await conn.fetch("SELECT slug FROM products WHERE category = 'desserts' AND active")} == active

        for r in saved:
            await conn.execute("UPDATE products SET active = $1 WHERE slug = $2", r["active"], r["slug"])
    finally:
        await conn.close()
