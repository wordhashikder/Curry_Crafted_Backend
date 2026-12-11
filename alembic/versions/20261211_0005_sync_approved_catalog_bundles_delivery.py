"""Synchronise approved Phase 1-5 product catalogue, 4-step chilled bundles, delivery rules, and deactivate 3 frozen desserts.

Safe, targeted, non-destructive data migration for existing production databases where insert-only
seeding does not update pre-existing rows. Preserves all product/bundle IDs, SKUs, stock quantities,
customer accounts, and historical orders.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-11 10:40:00
"""

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from alembic import op
from sqlalchemy import text

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FROZEN_DESSERT_SLUGS = ("chocolate-ice-cream", "vanilla-ice-cream", "cookie-dough")
CHILLED_BUNDLE_SLUGS = ("solo-supper", "dinner-for-two", "family-table")


def _load_seed() -> dict:
    seed_path = Path(__file__).resolve().parents[2] / "app" / "seed" / "data" / "seed.json"
    return json.loads(seed_path.read_text(encoding="utf-8"))


def upgrade() -> None:
    bind = op.get_bind()
    seed = _load_seed()
    now = datetime.now(UTC)

    # 1. Sync approved product names, prices, portions (variants), categories, and descriptions by slug.
    for p in seed.get("products", []):
        if not p.get("active", True):
            continue
        bind.execute(
            text(
                """
                UPDATE products
                SET name = :name,
                    category = :category,
                    short_description = :short_description,
                    description = :description,
                    variants = CAST(:variants AS jsonb),
                    dietary = CAST(:dietary AS jsonb),
                    spice_level = :spice_level,
                    storage = :storage,
                    preparation = CAST(:preparation AS jsonb),
                    servings = :servings,
                    updated_at = :updated_at
                WHERE slug = :slug
                """
            ),
            {
                "slug": p["slug"],
                "name": p["name"],
                "category": p["category"],
                "short_description": p.get("shortDescription", ""),
                "description": p.get("description", ""),
                "variants": json.dumps(p.get("variants", [])),
                "dietary": json.dumps(p.get("dietary", [])),
                "spice_level": int(p.get("spiceLevel", 0)),
                "storage": p.get("storage", ""),
                "preparation": json.dumps(p.get("preparation", [])),
                "servings": p.get("servings", ""),
                "updated_at": now,
            },
        )

    # 2. Deactivate the 3 frozen desserts (preserve rows, do not delete).
    bind.execute(
        text(
            """
            UPDATE products
            SET active = false,
                updated_at = :updated_at
            WHERE slug = ANY(:slugs)
            """
        ),
        {"slugs": list(FROZEN_DESSERT_SLUGS), "updated_at": now},
    )

    # 3. Sync the 3 chilled bundles (4-step selectable curries/rice/naan/desserts, +£1.99 Lamb, add-ons).
    for b in seed.get("bundles", []):
        if b.get("slug") not in CHILLED_BUNDLE_SLUGS:
            continue
        bind.execute(
            text(
                """
                UPDATE bundles
                SET name = :name,
                    tagline = :tagline,
                    description = :description,
                    price_pence = :price_pence,
                    original_price_pence = :original_price_pence,
                    config = CAST(:config AS jsonb)
                WHERE slug = :slug
                """
            ),
            {
                "slug": b["slug"],
                "name": b["name"],
                "tagline": b.get("tagline", ""),
                "description": b.get("description", ""),
                "price_pence": int(b["pricePence"]),
                "original_price_pence": int(b.get("originalPricePence") or 0),
                "config": json.dumps(b.get("config")) if b.get("config") is not None else None,
            },
        )

    # 4. Update chilled delivery rules & schedule in site_settings.store_config (preserving all other keys).
    row = bind.execute(text("SELECT value FROM site_settings WHERE key = 'store_config'")).fetchone()
    if row and row[0]:
        cfg = json.loads(row[0]) if isinstance(row[0], str) else dict(row[0])
        cfg.setdefault("delivery", {}).setdefault("chilled", {})
        cfg["delivery"]["chilled"]["minOrderPence"] = 2000
        cfg["delivery"]["chilled"]["chargePence"] = 400
        cfg["delivery"]["chilled"]["freeOverPence"] = 3000

        cfg.setdefault("chilledSchedule", {})
        cfg["chilledSchedule"]["deliveryWeekdays"] = [5, 6]
        cfg["chilledSchedule"]["cutoffHour"] = 20
        cfg["chilledSchedule"]["cutoffDaysBefore"] = 1

        bind.execute(
            text("UPDATE site_settings SET value = CAST(:value AS jsonb), updated_at = :updated_at WHERE key = 'store_config'"),
            {"value": json.dumps(cfg), "updated_at": now},
        )


def downgrade() -> None:
    bind = op.get_bind()
    now = datetime.now(UTC)

    # Re-activate the 3 frozen desserts.
    bind.execute(
        text("UPDATE products SET active = true, updated_at = :updated_at WHERE slug = ANY(:slugs)"),
        {"slugs": list(FROZEN_DESSERT_SLUGS), "updated_at": now},
    )

    # Restore previous delivery rules in store_config.
    row = bind.execute(text("SELECT value FROM site_settings WHERE key = 'store_config'")).fetchone()
    if row and row[0]:
        cfg = json.loads(row[0]) if isinstance(row[0], str) else dict(row[0])
        cfg.setdefault("delivery", {}).setdefault("chilled", {})
        cfg["delivery"]["chilled"]["chargePence"] = 399
        cfg["delivery"]["chilled"]["freeOverPence"] = 4000
        cfg.setdefault("chilledSchedule", {})
        cfg["chilledSchedule"]["deliveryWeekdays"] = [3, 4, 5, 6]
        cfg["chilledSchedule"]["cutoffHour"] = 12
        cfg["chilledSchedule"]["cutoffDaysBefore"] = 2
        bind.execute(
            text("UPDATE site_settings SET value = CAST(:value AS jsonb), updated_at = :updated_at WHERE key = 'store_config'"),
            {"value": json.dumps(cfg), "updated_at": now},
        )
