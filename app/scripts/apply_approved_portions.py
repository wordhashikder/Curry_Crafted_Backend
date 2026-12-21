"""Apply approved portion/weight corrections to the 29 matched non-curry products.

Strict scope:
  - Keeps "Pack · 500g" on all 35 matched individual curries.
  - Leaves the 6 matched drinks without a size: the reference site shows none (superseded the earlier 275ml/330ml/500ml values, Dec 2026).
  - Sets "Pack of 4" on Poppadoms (verified by Chilled Curry Company description: "Four crispy, seasoned lentil crisps").
  - Clears unverified "Pack · 500g" label (sets to "") on the remaining 22 matched non-curries
    so no unsupported 500g weight is shown or invented.
  - Leaves the 3 extra Curry Crafted products (dal-makhani, mango-lassi, apple-and-passion-fruit),
    all 6 inactive legacy products, and all bundles completely untouched.

Usage:
    uv run python -m app.scripts.apply_approved_portions
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from sqlalchemy import select

from app.core.database import dispose_engine, session_factory
from app.models import Product
from app.utils.dates import utcnow

SEED_FILE = Path(__file__).resolve().parent.parent / "seed" / "data" / "seed.json"

# Exact approved portion/quantity updates for matched non-curry products ONLY.
# (35 matched curries remain "Pack · 500g"; 3 extra Curry Crafted products remain untouched.)
PORTION_UPDATES: dict[str, str] = {
    # 6 matched drinks — the reference site shows no bottle/can size, so none is shown here either
    "appletiser": "",
    "apple-and-mango": "",
    "apple-and-raspberry": "",
    "cola-barr": "",
    "sparkling-mango": "",
    "water": "",
    # Verified count from Chilled Curry Company verbatim description ("Four crispy, seasoned lentil crisps")
    "popadoms": "Pack of 4",
    # 22 matched non-curries with no verified weight/quantity on reference — remove incorrect "Pack · 500g" without inventing values
    "chicken-pakora": "",
    "onion-bhajis": "",
    "saag-bhaji-fritters": "",
    "seekh-kabab": "",
    "egg-fried-rice": "",
    "garlic-fried-rice": "",
    "mushroom-pulao-rice": "",
    "jeera-basmati-rice": "",
    "basmati-rice": "",
    "garlic-naan": "",
    "qeema-naan": "",
    "peshawari-naan": "",
    "butter-naan": "",
    "mint-raita": "",
    "sweet-chilli-sauce": "",
    "apple-crumble": "",
    "brownie": "",
    "chocolate-fudge-cake": "",
    "chocolate-ice-cream": "",
    "cookie-dough": "",
    "sticky-toffee-pudding": "",
    "vanilla-ice-cream": "",
}


def sync_seed(seed_path: Path = SEED_FILE) -> int:
    data = json.loads(seed_path.read_text(encoding="utf-8"))
    changed = 0
    for item in data["products"]:
        slug = item["slug"]
        if slug not in PORTION_UPDATES:
            continue
        new_label = PORTION_UPDATES[slug]
        if item.get("variants") and item["variants"][0].get("label") != new_label:
            item["variants"][0]["label"] = new_label
            changed += 1
    seed_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return changed


async def sync_db() -> int:
    now = utcnow()
    changed = 0
    async with session_factory()() as s:
        for p in (await s.scalars(select(Product).order_by(Product.id))).all():
            if p.slug not in PORTION_UPDATES:
                continue
            new_label = PORTION_UPDATES[p.slug]
            variants = [dict(v) for v in (p.variants or [])]
            if variants and variants[0].get("label") != new_label:
                variants[0]["label"] = new_label
                p.variants = variants
                p.updated_at = now
                changed += 1
        await s.commit()
    return changed


def main() -> None:
    seed_n = sync_seed()

    async def run() -> int:
        try:
            return await sync_db()
        finally:
            await dispose_engine()

    db_n = asyncio.run(run())
    print(f"apply_approved_portions complete: seed_updated={seed_n} db_updated={db_n}")


if __name__ == "__main__":
    main()
