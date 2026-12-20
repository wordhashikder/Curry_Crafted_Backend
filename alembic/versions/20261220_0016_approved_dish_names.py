"""Approved dish-name spellings (client approval, 20 December 2026).

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-20 14:00:00

Data only, no schema change. Slugs, ids, prices and images are untouched, so links, baskets and order history keep working.
A name (and its image alt text) changes only while it still holds the exact old seeded name, so a name edited in the admin
dashboard is left alone, and running it twice changes nothing. Meal-bundle add-on titles are updated the same way.
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# slug -> (old name, new name)
RENAMES: dict[str, tuple[str, str]] = {
    "tarka-dal": ("Tarka Daal", "Tarka Dal"),
    "saag-bhaji-fritters": ("Saag Bhajee Fritters", "Saag Bhaji Fritters"),
    "saag-bhaji-curry": ("Saag Bhajee Curry", "Saag Bhaji Curry"),
    "matar-paneer": ("Mattar Paneer", "Matar Paneer"),
    "kahari-chicken-tikka": ("Kahari Chicken Tikka", "Karahi Chicken Tikka"),
    "seekh-kabab": ("Sheek Kebabs", "Seekh Kebabs"),
    "apple-and-passion-fruit": ("Apple and Passion Fruit", "J2O Apple & Passion Fruit"),
}
BUNDLE_TITLE_REPLACEMENTS: list[tuple[str, str]] = [("Add Sheek Kebabs", "Add Seekh Kebabs")]


def upgrade() -> None:
    conn = op.get_bind()
    for slug, (old, new) in RENAMES.items():
        conn.execute(
            sa.text("UPDATE products SET name = :new, updated_at = now() WHERE slug = :slug AND name = :old"),
            {"new": new, "old": old, "slug": slug},
        )
        conn.execute(
            sa.text("UPDATE products SET image_alt = :new WHERE slug = :slug AND image_alt = :old"),
            {"new": new, "old": old, "slug": slug},
        )

    for bid, raw in conn.execute(sa.text("SELECT id, config FROM bundles")).fetchall():
        if raw is None:
            continue
        before = json.dumps(raw if not isinstance(raw, str) else json.loads(raw), ensure_ascii=False)
        after = before
        for old, new in BUNDLE_TITLE_REPLACEMENTS:
            after = after.replace(old, new)
        if after != before:
            conn.execute(sa.text("UPDATE bundles SET config = CAST(:c AS jsonb) WHERE id = :id"), {"c": after, "id": bid})


def downgrade() -> None:
    # Name corrections are not reversed.
    pass
