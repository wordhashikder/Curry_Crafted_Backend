"""LEGACY — DO NOT RUN. Superseded by migrations 0016-0019 (pack sizes, bundle structure).
Running it would put "Pack · 500g" on every product and restore the old rice/naan bundle steps.

Synchronise 500g pack sizes across all products and Chilled Curry Company Meal Bundles.

Safe and idempotent:
  1. Ensures every product in seed.json and PostgreSQL has "Pack · 500g" as its pack size label.
  2. Updates the 3 chilled bundles (solo-supper, dinner-for-two, family-table) in place by slug
     (preserving IDs and leaving frozen bundles untouched) with Chilled Curry Company's exact
     names, taglines, descriptions, base/original prices, fixed staples, curry/dessert steps,
     Lamb +£1.99 upgrades, and optional paid add-ons.

Usage:
    uv run python -m app.scripts.sync_bundles_and_pack_sizes
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.core.database import dispose_engine, session_factory
from app.models import Bundle, Product
from app.utils.dates import utcnow

SEED_FILE = Path(__file__).resolve().parent.parent / "seed" / "data" / "seed.json"
PACK_SIZE_LABEL = "Pack · 500g"

CURRY_INCLUDED = ["chicken-bhuna", "chicken-korma", "chicken-madras", "chicken-tikka-masala"]
CURRY_UPGRADES = [
    {"slug": "lamb-bhuna", "surchargePence": 199},
    {"slug": "lamb-madras", "surchargePence": 199},
]
DESSERT_INCLUDED = ["apple-crumble", "brownie", "chocolate-fudge-cake", "cookie-dough", "sticky-toffee-pudding"]
ICE_CREAM_ADDON = {
    "id": "ice-cream",
    "title": "Add Ice Cream",
    "pricePence": 150,
    "originalPricePence": 250,
    "requiredQty": 1,
    "eligibleSlugs": ["chocolate-ice-cream", "vanilla-ice-cream"],
}
STARTER_SLUGS = ["chicken-pakora", "onion-bhajis", "saag-bhaji-fritters", "seekh-kabab"]

CHILLED_BUNDLES: dict[str, dict[str, Any]] = {
    "solo-supper": {
        "name": "The Solo Artisan Box",
        "tagline": "Your perfect solo curry night",
        "description": "1 Pilau Rice, 1 Plain Naan, 1 Artisan Dessert — plus pick any 1 chicken curry",
        "serves": "Serves 1",
        "mainsCount": 1,
        "sidesCount": 2,
        "pricePence": 999,
        "originalPricePence": 1319,
        "config": {
            "fixedItems": [
                {"slug": "jeera-basmati-rice", "label": "Pilau Rice", "qty": 1},
                {"slug": "butter-naan", "label": "Plain Naan", "qty": 1},
            ],
            "steps": [
                {
                    "id": "curries",
                    "title": "Pick Your Chicken Curry",
                    "subtitle": "Choose 1 curry — or upgrade to lamb for +£1.99",
                    "requiredQty": 1,
                    "includedSlugs": CURRY_INCLUDED,
                    "upgradeOptions": CURRY_UPGRADES,
                },
                {
                    "id": "desserts",
                    "title": "Artisan Dessert",
                    "subtitle": "Choose 1 artisan dessert",
                    "requiredQty": 1,
                    "includedSlugs": DESSERT_INCLUDED,
                    "upgradeOptions": [],
                },
            ],
            "addons": [
                ICE_CREAM_ADDON,
                {
                    "id": "chicken-pakora",
                    "title": "Add Chicken Pakora",
                    "pricePence": 199,
                    "originalPricePence": 279,
                    "requiredQty": 1,
                    "eligibleSlugs": ["chicken-pakora"],
                },
                {
                    "id": "sheek-kebabs",
                    "title": "Add Seekh Kebabs",
                    "pricePence": 199,
                    "originalPricePence": 279,
                    "requiredQty": 1,
                    "eligibleSlugs": ["seekh-kabab"],
                },
            ],
        },
    },
    "dinner-for-two": {
        "name": "Artisan Starter Bundle",
        "tagline": "Share something special",
        "description": "2 Pilau Rice, 1 Garlic Naan, 2 Mint Sauce Pots, 2 Artisan Desserts — plus pick any 2 chicken curries",
        "serves": "Serves 2",
        "mainsCount": 2,
        "sidesCount": 5,
        "pricePence": 1999,
        "originalPricePence": 2998,
        "config": {
            "fixedItems": [
                {"slug": "jeera-basmati-rice", "label": "Pilau Rice", "qty": 2},
                {"slug": "garlic-naan", "label": "Garlic Naan", "qty": 1},
                {"slug": "mint-raita", "label": "Mint Sauce", "qty": 2},
            ],
            "steps": [
                {
                    "id": "curries",
                    "title": "Pick Your Chicken Curries",
                    "subtitle": "Choose 2 curries — or upgrade any to lamb for +£1.99 each",
                    "requiredQty": 2,
                    "includedSlugs": CURRY_INCLUDED,
                    "upgradeOptions": CURRY_UPGRADES,
                },
                {
                    "id": "desserts",
                    "title": "Artisan Desserts",
                    "subtitle": "Choose 2 artisan desserts",
                    "requiredQty": 2,
                    "includedSlugs": DESSERT_INCLUDED,
                    "upgradeOptions": [],
                },
            ],
            "addons": [
                ICE_CREAM_ADDON,
                {
                    "id": "starters-2",
                    "title": "Add 2 Artisan Starters",
                    "pricePence": 399,
                    "originalPricePence": 558,
                    "requiredQty": 2,
                    "eligibleSlugs": STARTER_SLUGS,
                },
            ],
        },
    },
    "family-table": {
        "name": "The Family Feast",
        "tagline": "Feed the whole family",
        "description": "4 Pilau Rice, 2 Plain Naans, 2 Mint Sauce Pots, 2 Packs Poppadoms, 2 Artisan Desserts — plus pick any 4 chicken curries",
        "serves": "Serves 4",
        "mainsCount": 4,
        "sidesCount": 10,
        "pricePence": 3999,
        "originalPricePence": 5016,
        "config": {
            "fixedItems": [
                {"slug": "jeera-basmati-rice", "label": "Pilau Rice", "qty": 4},
                {"slug": "butter-naan", "label": "Plain Naan", "qty": 2},
                {"slug": "mint-raita", "label": "Mint Sauce", "qty": 2},
                {"slug": "popadoms", "label": "Poppadoms", "qty": 2},
            ],
            "steps": [
                {
                    "id": "curries",
                    "title": "Pick Your Chicken Curries",
                    "subtitle": "Choose 4 curries — or upgrade any to lamb for +£1.99 each",
                    "requiredQty": 4,
                    "includedSlugs": CURRY_INCLUDED,
                    "upgradeOptions": CURRY_UPGRADES,
                },
                {
                    "id": "desserts",
                    "title": "Artisan Desserts",
                    "subtitle": "Choose 2 artisan desserts",
                    "requiredQty": 2,
                    "includedSlugs": DESSERT_INCLUDED,
                    "upgradeOptions": [],
                },
            ],
            "addons": [
                ICE_CREAM_ADDON,
                {
                    "id": "starters-4",
                    "title": "Add 4 Artisan Starters",
                    "pricePence": 699,
                    "originalPricePence": 1116,
                    "requiredQty": 4,
                    "eligibleSlugs": STARTER_SLUGS,
                },
            ],
        },
    },
}


def sync_seed(seed_path: Path = SEED_FILE) -> dict[str, int]:
    data = json.loads(seed_path.read_text(encoding="utf-8"))
    pack_updated = 0
    for p in data["products"]:
        if p.get("variants") and p["variants"][0].get("label") != PACK_SIZE_LABEL:
            p["variants"][0]["label"] = PACK_SIZE_LABEL
            pack_updated += 1
    bundles_updated = 0
    for b in data["bundles"]:
        spec = CHILLED_BUNDLES.get(b["slug"])
        if not spec:
            continue
        changed = False
        for k, v in spec.items():
            if b.get(k) != v:
                b[k] = v
                changed = True
        if changed:
            bundles_updated += 1
    seed_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return {"pack_sizes_updated": pack_updated, "bundles_updated": bundles_updated}


async def sync_db() -> dict[str, int]:
    now = utcnow()
    pack_updated = 0
    bundles_updated = 0
    async with session_factory()() as s:
        for p in (await s.scalars(select(Product).order_by(Product.id))).all():
            variants = [dict(v) for v in (p.variants or [])]
            if variants and variants[0].get("label") != PACK_SIZE_LABEL:
                variants[0]["label"] = PACK_SIZE_LABEL
                p.variants = variants
                p.updated_at = now
                pack_updated += 1
        for b in (await s.scalars(select(Bundle).order_by(Bundle.id))).all():
            spec = CHILLED_BUNDLES.get(b.slug)
            if not spec:
                continue
            changed = False
            pairs = [
                ("name", spec["name"]),
                ("tagline", spec["tagline"]),
                ("description", spec["description"]),
                ("serves", spec["serves"]),
                ("mains_count", spec["mainsCount"]),
                ("sides_count", spec["sidesCount"]),
                ("price_pence", spec["pricePence"]),
                ("original_price_pence", spec["originalPricePence"]),
                ("config", spec["config"]),
            ]
            for attr, val in pairs:
                if getattr(b, attr) != val:
                    setattr(b, attr, val)
                    changed = True
            if changed:
                bundles_updated += 1
        await s.commit()
    return {"pack_sizes_updated": pack_updated, "bundles_updated": bundles_updated}


def main() -> None:
    seed_res = sync_seed()
    print("seed.json:", json.dumps(seed_res))

    async def run() -> dict[str, int]:
        try:
            return await sync_db()
        finally:
            await dispose_engine()

    db_res = asyncio.run(run())
    print("database:", json.dumps(db_res))


if __name__ == "__main__":
    main()
