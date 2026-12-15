"""Customers, loyalty, promotions, newsletter, FAQs, Stripe payments and refunds.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-15 21:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NOW = sa.text("now()")


def upgrade() -> None:
    # Customers: staff can deactivate an account (no sign-in); internal support notes.
    op.add_column("customers", sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.create_table(
        "customer_notes",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("customer_id", sa.Integer(), sa.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False),
        sa.Column("staff_id", sa.Integer(), sa.ForeignKey("staff.id", ondelete="SET NULL"), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
    )
    op.create_index("ix_customer_notes_customer_id", "customer_notes", ["customer_id"])

    # Loyalty: who made a manual adjustment.
    op.add_column("reward_transactions", sa.Column("created_by", sa.Integer(), sa.ForeignKey("staff.id", ondelete="SET NULL"), nullable=True))

    # Promotions: optional campaign rules. Existing codes keep working exactly as before (all defaults are "no restriction").
    op.add_column("promo_codes", sa.Column("scope", sa.String(10), nullable=False, server_default="all"))
    op.add_column("promo_codes", sa.Column("new_customers_only", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("promo_codes", sa.Column("starts_on", sa.String(10), nullable=True))
    op.add_column("promo_codes", sa.Column("ends_on", sa.String(10), nullable=True))
    op.add_column("promo_codes", sa.Column("usage_limit", sa.Integer(), nullable=True))
    op.add_column("promo_codes", sa.Column("per_customer_limit", sa.Integer(), nullable=True))
    op.add_column("promo_codes", sa.Column("created_at", sa.DateTime(timezone=True), nullable=True))

    # Newsletter: consent record and unsubscribe tracking. Everyone already on the list consented when they signed up.
    op.add_column("newsletter_subscribers", sa.Column("status", sa.String(14), nullable=False, server_default="subscribed"))
    op.add_column("newsletter_subscribers", sa.Column("source", sa.String(30), nullable=False, server_default="website"))
    op.add_column("newsletter_subscribers", sa.Column("consented_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("newsletter_subscribers", sa.Column("unsubscribed_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE newsletter_subscribers SET consented_at = created_at")

    # FAQs managed in the dashboard.
    op.create_table(
        "faqs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("question", sa.String(300), nullable=False),
        sa.Column("answer", sa.Text(), nullable=False),
        sa.Column("category", sa.String(60), nullable=False, server_default="General"),
        sa.Column("display_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
    )

    # Stripe.
    op.add_column("orders", sa.Column("refunded_pence", sa.Integer(), nullable=False, server_default="0"))
    op.create_table(
        "payments",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("provider", sa.String(10), nullable=False, server_default="stripe"),
        sa.Column("session_id", sa.String(120), nullable=False),
        sa.Column("payment_intent_id", sa.String(120), nullable=True),
        sa.Column("amount_pence", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False, server_default="gbp"),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("method_brand", sa.String(30), nullable=True),
        sa.Column("method_last4", sa.String(4), nullable=True),
        sa.Column("webhook_verified", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("session_id", name="uq_payments_session_id"),
        sa.UniqueConstraint("payment_intent_id", name="uq_payments_payment_intent_id"),
    )
    op.create_index("ix_payments_order_id", "payments", ["order_id"])
    op.create_table(
        "refunds",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("payment_id", sa.Integer(), sa.ForeignKey("payments.id", ondelete="CASCADE"), nullable=False),
        sa.Column("amount_pence", sa.Integer(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("stripe_refund_id", sa.String(120), nullable=True),
        sa.Column("failure", sa.String(200), nullable=True),
        sa.Column("issued_by", sa.Integer(), sa.ForeignKey("staff.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.UniqueConstraint("stripe_refund_id", name="uq_refunds_stripe_refund_id"),
    )
    op.create_index("ix_refunds_order_id", "refunds", ["order_id"])
    op.create_index("ix_refunds_payment_id", "refunds", ["payment_id"])
    op.create_table(
        "stripe_events",
        sa.Column("id", sa.String(120), primary_key=True),
        sa.Column("type", sa.String(80), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("outcome", sa.String(12), nullable=False, server_default="processed"),
    )


def downgrade() -> None:
    op.drop_table("stripe_events")
    op.drop_table("refunds")
    op.drop_table("payments")
    op.drop_column("orders", "refunded_pence")
    op.drop_table("faqs")
    for col in ("unsubscribed_at", "consented_at", "source", "status"):
        op.drop_column("newsletter_subscribers", col)
    for col in ("created_at", "per_customer_limit", "usage_limit", "ends_on", "starts_on", "new_customers_only", "scope"):
        op.drop_column("promo_codes", col)
    op.drop_column("reward_transactions", "created_by")
    op.drop_table("customer_notes")
    op.drop_column("customers", "active")
