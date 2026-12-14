"""Review moderation: who approved or rejected a review, and when; index on the status used by the admin filter.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-14 17:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("order_reviews", sa.Column("moderated_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("order_reviews", sa.Column("moderated_by", sa.String(length=120), nullable=True))
    op.create_index(op.f("ix_order_reviews_status"), "order_reviews", ["status"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_order_reviews_status"), table_name="order_reviews")
    op.drop_column("order_reviews", "moderated_by")
    op.drop_column("order_reviews", "moderated_at")
