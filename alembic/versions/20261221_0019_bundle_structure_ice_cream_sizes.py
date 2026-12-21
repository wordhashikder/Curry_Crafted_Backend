"""Meal bundles as specified by the client, ice creams hidden, sizes only where the reference site shows them.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-21 13:00:00

Data only, no schema change. Every step changes a value only while it still holds what this project seeded, so anything
edited in the admin dashboard is left alone, and running it twice changes nothing.

1. The three chilled meal bundles (client message of 20 December 2026):
   - the curry choice gains the vegetarian curry (Balti Vegetables) at no extra charge;
   - the rice and naan choices are removed and replaced by fixed, "Included" items: Pilau Rice and Plain Naan
     (Solo 1 + 1, Starter 2 + 1, Family 4 + 2); the mint sauces and poppadoms already fixed stay as they are;
   - the customer is left with two choices: curries and desserts. Prices, the lamb supplement and the optional add-ons
     are not touched.
2. Chocolate and vanilla ice cream are hidden from the website and the meal deals (active = false). They are kept in
   the database, and the bundle add-on definition is kept, so switching them back on in the dashboard restores them.
3. Sizes shown only where the reference website shows one: a leftover "Pack · 500g" or drink volume on a side, sauce,
   dessert or drink is cleared. Curries keep "Pack · 500g" and Poppadoms keep "Pack of 4".
"""

import json
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

VEGETARIAN_CURRY = "garden-vegetable-curry"  # sold as "Balti Vegetables"
PILAU_RICE = "jeera-basmati-rice"  # sold as "Pilau Rice"
PLAIN_NAAN = "butter-naan"  # sold as "Plain Naan"
ICE_CREAM_SLUGS = ("chocolate-ice-cream", "vanilla-ice-cream")

# bundle slug -> (Pilau Rice qty, Plain Naan qty, previous description, new description, new sides_count)
BUNDLES: dict[str, tuple[int, int, str, str, int]] = {
    "solo-supper": (
        1,
        1,
        "Pick any 1 curry, 1 rice, 1 naan and 1 artisan dessert, or upgrade to lamb for +£1.99",
        "1 Pilau Rice and 1 Plain Naan included, plus pick any 1 curry and 1 artisan dessert, or upgrade to lamb for +£1.99",
        1,
    ),
    "dinner-for-two": (
        2,
        1,
        "2 Mint Sauce Pots included, plus pick 2 curries, 2 rice portions, 1 naan and 2 artisan desserts",
        "2 Pilau Rice, 1 Plain Naan and 2 Mint Sauce Pots included, plus pick 2 curries and 2 artisan desserts",
        2,
    ),
    "family-table": (
        4,
        2,
        "2 Mint Sauce Pots & 2 Packs of Poppadoms included, plus pick 4 curries, 4 rice portions, 2 naans and 2 artisan desserts",
        "4 Pilau Rice, 2 Plain Naan, 2 Mint Sauce Pots and 2 Packs of Poppadoms included, plus pick 4 curries and 2 artisan desserts",
        2,
    ),
}

# Sizes this project once put on non-curry products; the reference website shows none of them.
STALE_SIZE_LABELS = ("Pack · 500g", "Bottle · 275ml", "Can · 330ml", "Bottle · 500ml")
NON_CURRY_CATEGORIES = ("sides", "accompaniments", "desserts", "drinks")


def restructure(slug: str, config: dict[str, Any]) -> dict[str, Any] | None:
    """Return the new bundle config, or None when the bundle no longer has the seeded rice/naan choices."""
    rice_qty, naan_qty = BUNDLES[slug][0], BUNDLES[slug][1]
    steps = config.get("steps") or []
    ids = {s.get("id") for s in steps}
    if not {"rice", "naan"} <= ids:
        return None  # already restructured or edited in the dashboard
    new = json.loads(json.dumps(config))
    new["steps"] = [s for s in new["steps"] if s.get("id") not in ("rice", "naan")]
    for s in new["steps"]:
        if s.get("id") == "curries" and VEGETARIAN_CURRY not in s["includedSlugs"]:
            s["includedSlugs"].append(VEGETARIAN_CURRY)
    kept = [f for f in new.get("fixedItems") or [] if f.get("slug") not in (PILAU_RICE, PLAIN_NAAN)]
    new["fixedItems"] = [
        {"slug": PILAU_RICE, "label": "Pilau Rice", "qty": rice_qty},
        {"slug": PLAIN_NAAN, "label": "Plain Naan", "qty": naan_qty},
        *kept,
    ]
    return new


def upgrade() -> None:
    bind = op.get_bind()

    rows = bind.execute(sa.text("SELECT slug, description, config FROM bundles WHERE slug = ANY(:slugs)"), {"slugs": list(BUNDLES)}).all()
    for slug, _description, config in rows:
        if not config:
            continue
        new_config = restructure(slug, config)
        if new_config is None:
            continue
        _, _, old_description, new_description, sides = BUNDLES[slug]
        bind.execute(
            sa.text(
                "UPDATE bundles SET config = CAST(:config AS jsonb), sides_count = :sides, "
                "description = CASE WHEN description = :old THEN :new ELSE description END WHERE slug = :slug"
            ),
            {"config": json.dumps(new_config, ensure_ascii=False), "sides": sides, "old": old_description, "new": new_description, "slug": slug},
        )

    bind.execute(
        sa.text("UPDATE products SET active = false, updated_at = now() WHERE slug = ANY(:slugs) AND active"),
        {"slugs": list(ICE_CREAM_SLUGS)},
    )

    bind.execute(
        sa.text(
            "UPDATE products SET variants = jsonb_set(variants, '{0,label}', '\"\"'::jsonb), updated_at = now() "
            "WHERE category = ANY(:cats) AND slug <> 'popadoms' AND jsonb_array_length(variants) > 0 "
            "AND variants->0->>'label' = ANY(:labels)"
        ),
        {"cats": list(NON_CURRY_CATEGORIES), "labels": list(STALE_SIZE_LABELS)},
    )


def downgrade() -> None:
    # Content and range decisions are not reversed; switch the ice creams back on in the dashboard if needed.
    pass
