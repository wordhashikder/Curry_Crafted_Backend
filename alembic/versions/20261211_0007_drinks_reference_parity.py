"""Align all 8 Drinks with Chilled Curry Company reference parity (Option A).

- Clear variants[0].label (packSize) to '' on all Drinks
- Clear servings ('Serves 1' -> '') on all Drinks
- Title-case 'Apple and Passion Fruit' and 'Mango Lassi'
Preserves all prices, descriptions, images, availability, and non-drink categories.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-11 12:06:00
"""

from collections.abc import Sequence
from datetime import UTC, datetime

from alembic import op
from sqlalchemy import text

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PREV_DRINK_LABELS = {
    "appletiser": "Bottle · 275ml",
    "cola-barr": "Can · 330ml",
    "apple-and-mango": "Bottle · 275ml",
    "apple-and-raspberry": "Bottle · 275ml",
    "sparkling-mango": "Can · 330ml",
    "water": "Bottle · 500ml",
}


def upgrade() -> None:
    bind = op.get_bind()
    now = datetime.now(UTC)

    # 1. Remove pack-size/volume labels and 'Serves 1' from all Drinks.
    bind.execute(
        text(
            """
            UPDATE products
            SET variants = CASE
                    WHEN jsonb_array_length(variants) > 0
                    THEN jsonb_set(variants, '{0,label}', '""'::jsonb)
                    ELSE variants
                END,
                servings = '',
                updated_at = :updated_at
            WHERE category = 'drinks'
            """
        ),
        {"updated_at": now},
    )

    # 2. Title-case the two Curry Crafted-only drink names.
    bind.execute(
        text("UPDATE products SET name = 'Apple and Passion Fruit', updated_at = :updated_at WHERE slug = 'apple-and-passion-fruit'"),
        {"updated_at": now},
    )
    bind.execute(
        text("UPDATE products SET name = 'Mango Lassi', updated_at = :updated_at WHERE slug = 'mango-lassi'"),
        {"updated_at": now},
    )


def downgrade() -> None:
    bind = op.get_bind()
    now = datetime.now(UTC)

    bind.execute(
        text("UPDATE products SET servings = 'Serves 1', updated_at = :updated_at WHERE category = 'drinks'"),
        {"updated_at": now},
    )
    for slug, label in PREV_DRINK_LABELS.items():
        bind.execute(
            text(
                """
                UPDATE products
                SET variants = jsonb_set(variants, '{0,label}', to_jsonb(CAST(:label AS text))),
                    updated_at = :updated_at
                WHERE slug = :slug AND jsonb_array_length(variants) > 0
                """
            ),
            {"slug": slug, "label": label, "updated_at": now},
        )
    bind.execute(
        text("UPDATE products SET name = 'Apple and passion fruit', updated_at = :updated_at WHERE slug = 'apple-and-passion-fruit'"),
        {"updated_at": now},
    )
    bind.execute(
        text("UPDATE products SET name = 'Mango lassi', updated_at = :updated_at WHERE slug = 'mango-lassi'"),
        {"updated_at": now},
    )
