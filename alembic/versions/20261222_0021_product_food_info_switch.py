"""Per-product switch for showing ingredients and allergens on the website.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-22 11:00:00

The dashboard has always saved Ingredients, Allergens (Contains), May contain and Allergen notes, but the public API never
sent them to the website, so they were stored and never shown. The Chilled Curry Company reference publishes no per-dish
ingredients or allergens on its website (they are printed on the pack), and the ingredient text already in the database was
never checked against the packs. So nothing is switched on here: every product starts with the new switch OFF, and a product
only shows its food information on the website once staff tick the switch for it in the dashboard.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("products", sa.Column("food_info_verified", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("products", "food_info_verified")
