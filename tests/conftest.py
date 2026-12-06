"""Test setup: a throwaway PostgreSQL database, migrated with Alembic and seeded, shared by the whole run.

Needs a reachable PostgreSQL server. TEST_DATABASE_URL (default: the local docker-compose server) names the
server; a database called currycraft_test is (re)created on it.
"""

import asyncio
import os
import re

import asyncpg
import pytest

ADMIN_URL = os.environ.get("TEST_DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/postgres")
TEST_DB = "currycraft_test"
TEST_URL = re.sub(r"/[^/]*$", f"/{TEST_DB}", ADMIN_URL).replace("postgresql://", "postgresql+asyncpg://", 1)

os.environ["DATABASE_URL"] = TEST_URL
os.environ["APP_ENV"] = "test"
os.environ["LOG_LEVEL"] = "WARNING"
os.environ["SEED_SUPERADMIN_EMAIL"] = "zade@currycraft.com"
os.environ["SEED_SUPERADMIN_PASSWORD"] = "test-initial-password"
os.environ["SEED_DEMO_DATA"] = "true"
os.environ["SEED_DEMO_CUSTOMER_PASSWORD"] = "Curry1234!"
os.environ["CLOUDINARY_URL"] = ""
os.environ["ALLOWED_ORIGINS"] = "http://localhost:3000"


async def _recreate() -> None:
    conn = await asyncpg.connect(ADMIN_URL)
    try:
        await conn.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        await conn.execute(f"CREATE DATABASE {TEST_DB}")
    finally:
        await conn.close()


def _migrate_and_seed() -> None:
    from alembic.config import Config

    from alembic import command
    from app.core.config import get_settings

    get_settings.cache_clear()
    cfg = Config(os.path.join(os.path.dirname(__file__), "..", "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(os.path.dirname(__file__), "..", "alembic"))
    command.upgrade(cfg, "head")
    from app.core.database import dispose_engine
    from app.seed.__main__ import seed

    async def run() -> None:
        await seed()
        await dispose_engine()

    asyncio.run(run())


@pytest.fixture(scope="session", autouse=True)
def database() -> None:
    asyncio.run(_recreate())
    _migrate_and_seed()


@pytest.fixture(autouse=True)
def _reset_limits() -> None:
    from app.core import ratelimit
    from app.services import settings

    ratelimit.reset()
    settings.override_site_settings(None)
