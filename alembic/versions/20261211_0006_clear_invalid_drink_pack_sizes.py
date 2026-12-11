"""Clear invalid 'Pack · 500g' label from two Curry Crafted-only drinks (no guessed volumes).

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-11 11:30:00
"""

from collections.abc import Sequence
from datetime import UTC, datetime

from alembic import op
from sqlalchemy import text

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DRINK_SLUGS = ("apple-and-passion-fruit", "mango-lassi")


def upgrade() -> None:
    bind = op.get_bind()
    bind.execute(
        text(
            """
            UPDATE products
            SET variants = jsonb_set(variants, '{0,label}', '""'::jsonb),
                updated_at = :updated_at
            WHERE slug = ANY(:slugs)
              AND jsonb_array_length(variants) > 0
              AND variants->0->>'label' = 'Pack · 500g'
            """
        ),
        {"slugs": list(DRINK_SLUGS), "updated_at": datetime.now(UTC)},
    )


def downgrade() -> None:
    bind = op.get_bind()
    bind.execute(
        text(
            """
            UPDATE products
            SET variants = jsonb_set(variants, '{0,label}', '"Pack · 500g"'::jsonb),
                updated_at = :updated_at
            WHERE slug = ANY(:slugs)
              AND jsonb_array_length(variants) > 0
              AND COALESCE(variants->0->>'label', '') = ''
            """
        ),
        {"slugs": list(DRINK_SLUGS), "updated_at": datetime.now(UTC)},
    )
