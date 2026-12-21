"""Migration 0019: bundle structure, hidden ice creams, and sizes only where the reference site shows them."""

import asyncio
import copy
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

_spec = importlib.util.spec_from_file_location("m0019", os.path.join(ROOT, "alembic", "versions", "20261221_0019_bundle_structure_ice_cream_sizes.py"))
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)  # type: ignore[union-attr]

CURRIES = ["chicken-bhuna", "chicken-korma", "chicken-madras", "chicken-tikka-masala", "garden-vegetable-curry"]
DESSERTS = ["apple-crumble", "brownie", "chocolate-fudge-cake", "cookie-dough", "sticky-toffee-pudding"]
LAMB = [{"slug": "lamb-bhuna", "surchargePence": 199}, {"slug": "lamb-madras", "surchargePence": 199}]
EXPECTED = {  # curries, desserts, fixed items in display order
    "solo-supper": (1, 1, [("jeera-basmati-rice", 1), ("butter-naan", 1)]),
    "dinner-for-two": (2, 2, [("jeera-basmati-rice", 2), ("butter-naan", 1), ("mint-raita", 2)]),
    "family-table": (4, 2, [("jeera-basmati-rice", 4), ("butter-naan", 2), ("mint-raita", 2), ("popadoms", 2)]),
}


def _cfg() -> Config:
    cfg = Config(os.path.join(ROOT, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(ROOT, "alembic"))
    return cfg


def _seed() -> dict:
    with open(SEED, encoding="utf-8") as fh:
        return json.load(fh)


def _check_bundle(slug: str, cfg: dict) -> None:
    curries, desserts, fixed = EXPECTED[slug]
    steps = {s["id"]: s for s in cfg["steps"]}
    assert list(steps) == ["curries", "desserts"]  # the customer chooses curries and desserts only
    assert steps["curries"]["requiredQty"] == curries and steps["curries"]["includedSlugs"] == CURRIES
    assert steps["curries"]["upgradeOptions"] == LAMB  # lamb supplement unchanged, charged per lamb curry
    assert steps["desserts"]["requiredQty"] == desserts and steps["desserts"]["includedSlugs"] == DESSERTS
    assert steps["desserts"]["upgradeOptions"] == []
    assert [(f["slug"], f["qty"]) for f in cfg["fixedItems"]] == fixed
    assert any(a["id"] == "ice-cream" for a in cfg["addons"])  # kept, so re-activating the ice creams restores it


def test_seed_matches_the_client_specification():
    data = _seed()
    prices = {b["slug"]: b["pricePence"] for b in data["bundles"]}
    assert (prices["solo-supper"], prices["dinner-for-two"], prices["family-table"]) == (999, 1999, 3999)
    for b in data["bundles"]:
        if b["slug"] in EXPECTED:
            _check_bundle(b["slug"], b["config"])
    active = {p["slug"]: p["active"] for p in data["products"]}
    assert active["chocolate-ice-cream"] is False and active["vanilla-ice-cream"] is False
    assert sum(active.values()) == 62
    for p in data["products"]:
        label = p["variants"][0]["label"]
        if p["category"] in ("chicken", "lamb", "vegetarian"):
            assert label == "Pack · 500g"
        elif p["slug"] == "popadoms":
            assert label == "Pack of 4"
        else:
            assert label == "", p["slug"]  # no size on the reference site, so none here
        assert p["servings"] == ""


async def test_0019_restructures_bundles_hides_ice_cream_and_clears_unsupported_sizes():
    conn = await asyncpg.connect(PG_URL)
    try:
        saved_b = await conn.fetch("SELECT slug, description, sides_count, config::text AS c FROM bundles")
        saved_p = await conn.fetch("SELECT slug, active, variants::text AS v FROM products")
        data = {b["slug"]: b for b in _seed()["bundles"]}

        # Put the shared test database back to what was live before this step.
        for slug, (rice_qty, naan_qty, old_desc, _new_desc, _sides) in m.BUNDLES.items():
            cfg = copy.deepcopy(data[slug]["config"])
            cfg["steps"][0]["includedSlugs"] = CURRIES[:4]
            rice = {
                "id": "rice",
                "title": "Pick Your Rice",
                "subtitle": "x",
                "requiredQty": rice_qty,
                "includedSlugs": ["jeera-basmati-rice", "basmati-rice"],
                "upgradeOptions": [],
            }
            naan = {"id": "naan", "title": "Pick Your Naan", "subtitle": "x", "requiredQty": naan_qty, "includedSlugs": ["butter-naan", "garlic-naan"], "upgradeOptions": []}
            cfg["steps"] = [cfg["steps"][0], rice, naan, cfg["steps"][1]]
            cfg["fixedItems"] = [f for f in cfg["fixedItems"] if f["slug"] not in ("jeera-basmati-rice", "butter-naan")]
            await conn.execute("UPDATE bundles SET config = $1::jsonb, description = $2, sides_count = 9 WHERE slug = $3", json.dumps(cfg), old_desc, slug)
        await conn.execute("UPDATE products SET active = true WHERE slug = ANY($1::text[])", list(m.ICE_CREAM_SLUGS))
        await conn.execute("UPDATE products SET variants = jsonb_set(variants, '{0,label}', '\"Pack · 500g\"') WHERE slug IN ('chicken-pakora', 'mint-raita', 'brownie')")
        await conn.execute("UPDATE products SET variants = jsonb_set(variants, '{0,label}', '\"Bottle · 275ml\"') WHERE slug = 'appletiser'")
        await conn.execute("UPDATE products SET variants = jsonb_set(variants, '{0,label}', '\"Pack of 6\"') WHERE slug = 'onion-bhajis'")  # typed in the admin
        curry_before = await conn.fetchval("SELECT variants->0->>'label' FROM products WHERE slug = 'chicken-korma'")

        await asyncio.to_thread(command.stamp, _cfg(), "0018")
        await asyncio.to_thread(command.upgrade, _cfg(), "0019")

        for slug in EXPECTED:
            row = await conn.fetchrow("SELECT description, sides_count, price_pence, config::text AS c FROM bundles WHERE slug = $1", slug)
            _check_bundle(slug, json.loads(row["c"]))
            assert row["description"] == m.BUNDLES[slug][3] and row["sides_count"] == m.BUNDLES[slug][4]
            assert row["price_pence"] == {"solo-supper": 999, "dinner-for-two": 1999, "family-table": 3999}[slug]
        for slug in m.ICE_CREAM_SLUGS:
            assert await conn.fetchrow("SELECT 1 FROM products WHERE slug = $1 AND active IS FALSE", slug)  # hidden, not deleted
        for slug in ("chicken-pakora", "mint-raita", "brownie", "appletiser"):
            assert await conn.fetchval("SELECT variants->0->>'label' FROM products WHERE slug = $1", slug) == ""
        assert await conn.fetchval("SELECT variants->0->>'label' FROM products WHERE slug = 'onion-bhajis'") == "Pack of 6"
        assert await conn.fetchval("SELECT variants->0->>'label' FROM products WHERE slug = 'popadoms'") == "Pack of 4"
        assert await conn.fetchval("SELECT variants->0->>'label' FROM products WHERE slug = 'chicken-korma'") == curry_before == "Pack · 500g"
        assert await conn.fetchval("SELECT version_num FROM alembic_version") == "0019"

        # Running the same step again changes nothing.
        before = [tuple(r) for r in await conn.fetch("SELECT slug, description, sides_count, config::text FROM bundles ORDER BY slug")]
        await asyncio.to_thread(command.downgrade, _cfg(), "0018")
        await asyncio.to_thread(command.upgrade, _cfg(), "0019")
        after = [tuple(r) for r in await conn.fetch("SELECT slug, description, sides_count, config::text FROM bundles ORDER BY slug")]
        assert before == after

        for r in saved_b:
            await conn.execute("UPDATE bundles SET description = $1, sides_count = $2, config = $3::jsonb WHERE slug = $4", r["description"], r["sides_count"], r["c"], r["slug"])
        for r in saved_p:
            await conn.execute("UPDATE products SET active = $1, variants = $2::jsonb WHERE slug = $3", r["active"], r["v"], r["slug"])
    finally:
        await conn.close()
