"""Products module: SKU, publication status, alt text, bestseller, relations, stock tracking, deletion record.

Existing products keep exactly how they look on the website today: they become "published", their alt text is
their name, and each gets a SKU such as CC-CHI-001.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-07 08:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_LIST = sa.text("'[]'::jsonb")


def upgrade() -> None:
    add = lambda col: op.add_column("products", col)  # noqa: E731
    add(sa.Column("sku", sa.String(length=40), nullable=True))
    add(sa.Column("status", sa.String(length=20), nullable=False, server_default="published"))
    add(sa.Column("image_alt", sa.Text(), nullable=False, server_default=""))
    add(sa.Column("bestseller", sa.Boolean(), nullable=False, server_default=sa.false()))
    add(sa.Column("related", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=JSON_LIST))
    add(sa.Column("addons", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=JSON_LIST))
    add(sa.Column("stock_tracked", sa.Boolean(), nullable=False, server_default=sa.false()))
    add(sa.Column("stock_qty", sa.Integer(), nullable=False, server_default="0"))
    add(sa.Column("low_stock_at", sa.Integer(), nullable=False, server_default="5"))
    op.create_unique_constraint(op.f("uq_products_sku"), "products", ["sku"])

    # Backfill: alt text = product name; SKU = CC-<first three letters of the category>-<number within category>.
    op.execute("UPDATE products SET image_alt = name WHERE image_alt = ''")
    op.execute(
        """
        UPDATE products p SET sku = s.sku FROM (
          SELECT id, 'CC-' || upper(left(category, 3)) || '-' || lpad(row_number() OVER (PARTITION BY category ORDER BY id)::text, 3, '0') AS sku
          FROM products
        ) s WHERE p.id = s.id AND p.sku IS NULL
        """
    )

    op.create_table(
        "deleted_products",
        sa.Column("slug", sa.String(length=120), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_by", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("slug", name=op.f("pk_deleted_products")),
    )


def downgrade() -> None:
    op.drop_table("deleted_products")
    op.drop_constraint(op.f("uq_products_sku"), "products", type_="unique")
    for col in (
        "low_stock_at",
        "stock_qty",
        "stock_tracked",
        "addons",
        "related",
        "bestseller",
        "image_alt",
        "status",
        "sku",
    ):
        op.drop_column("products", col)
