"""Remove the "Serves ..." serving-size text from products.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-20 17:30:00

Data only, no schema change. Client decision of 20 December 2026: the reference site shows no serving size, so the sides,
sauces and desserts no longer show "Serves 2", "Serves 2–3" and so on. Meal bundles keep their own "Serves ..." line.

A value is cleared only while it still holds one of the exact texts this project seeded, so a serving text typed in the admin
dashboard is left alone, and running it twice changes nothing.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SEEDED_SERVINGS = ("Serves 1–2", "Serves 2", "Serves 2–3", "Serves 4")


def upgrade() -> None:
    op.get_bind().execute(
        sa.text("UPDATE products SET servings = '', updated_at = now() WHERE servings = ANY(:vals)"),
        {"vals": list(SEEDED_SERVINGS)},
    )


def downgrade() -> None:
    # Content corrections are not reversed.
    pass
