"""Add product allergen_notes and structured bundle config/tagline/original_price_pence.

Revision ID: 20261208_0003
Revises: 20261207_0002
Create Date: 2026-12-08 15:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("products", sa.Column("allergen_notes", sa.Text(), nullable=False, server_default=""))
    op.add_column("bundles", sa.Column("tagline", sa.String(length=160), nullable=False, server_default=""))
    op.add_column("bundles", sa.Column("original_price_pence", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("bundles", sa.Column("config", postgresql.JSONB(astext_type=sa.Text()), nullable=True))


def downgrade() -> None:
    op.drop_column("bundles", "config")
    op.drop_column("bundles", "original_price_pence")
    op.drop_column("bundles", "tagline")
    op.drop_column("products", "allergen_notes")
