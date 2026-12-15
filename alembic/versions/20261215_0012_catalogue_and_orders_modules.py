"""Catalogue and Orders modules: categories, meal plan offerings, packing status, production runs, postcode labels.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-15 18:00:00
"""

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The categories products already use, in the order the Products form has always listed them.
CATEGORIES = [
    ("chicken", "Chicken", "Chicken curries, cooked fresh and ready to reheat."),
    ("lamb", "Lamb", "Slow-cooked lamb curries."),
    ("vegetarian", "Vegetarian", "Vegetarian curries and dal."),
    ("sides", "Sides", "Rice, naan and starters."),
    ("accompaniments", "Accompaniments", "Popadoms, chutneys and extras."),
    ("desserts", "Desserts", "Traditional sweets and chilled desserts."),
    ("drinks", "Drinks", "Lassis and soft drinks."),
]


def upgrade() -> None:
    categories = op.create_table(
        "categories",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("key", sa.String(40), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("display_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("key", name=op.f("uq_categories_key")),
    )
    now = datetime.now(UTC)
    op.bulk_insert(
        categories,
        [{"key": k, "name": n, "description": d, "display_order": i, "active": True, "created_at": now} for i, (k, n, d) in enumerate(CATEGORIES, start=1)],
    )

    op.create_table(
        "meal_plan_offerings",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("frequency", sa.String(12), nullable=False, server_default="weekly"),
        sa.Column("billing_confirmed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("bundle_id", sa.Integer(), sa.ForeignKey("bundles.id", ondelete="SET NULL", name=op.f("fk_meal_plan_offerings_bundle_id_bundles")), nullable=True),
        sa.Column("price_pence", sa.Integer(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=False, server_default=""),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("name", name=op.f("uq_meal_plan_offerings_name")),
    )
    op.create_table(
        "production_runs",
        sa.Column("day", sa.String(10), primary_key=True),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("updated_by", sa.String(120), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.add_column("orders", sa.Column("packing_status", sa.String(12), nullable=False, server_default="awaiting"))
    # Orders already delivered or collected were packed.
    op.execute("UPDATE orders SET packing_status = 'packed' WHERE status IN ('dispatched', 'ready', 'delivered', 'collected')")
    op.execute("UPDATE orders SET packing_status = 'in_progress' WHERE status = 'preparing'")
    op.add_column("chilled_postcodes", sa.Column("label", sa.String(80), nullable=False, server_default=""))


def downgrade() -> None:
    op.drop_column("chilled_postcodes", "label")
    op.drop_column("orders", "packing_status")
    op.drop_table("production_runs")
    op.drop_table("meal_plan_offerings")
    op.drop_table("categories")
