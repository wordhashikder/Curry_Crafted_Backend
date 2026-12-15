"""Stripe payments, refunds and the log of webhook events already handled."""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, created_at_column


class Payment(Base):
    """One Stripe Checkout payment for one order. Only Stripe's signed webhook (or a direct lookup at Stripe) sets it to paid."""

    __tablename__ = "payments"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str] = mapped_column(String(10), default="stripe")
    session_id: Mapped[str] = mapped_column(String(120), unique=True)  # Checkout Session, cs_...
    payment_intent_id: Mapped[str | None] = mapped_column(String(120), nullable=True, unique=True)  # pi_...
    amount_pence: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(3), default="gbp")
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending | succeeded | failed | expired
    method_brand: Mapped[str | None] = mapped_column(String(30), nullable=True)  # e.g. visa; never a card number
    method_last4: Mapped[str | None] = mapped_column(String(4), nullable=True)
    webhook_verified: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = created_at_column()
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Refund(Base):
    __tablename__ = "refunds"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    payment_id: Mapped[int] = mapped_column(ForeignKey("payments.id", ondelete="CASCADE"), index=True)
    amount_pence: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(12))  # pending | succeeded | failed
    stripe_refund_id: Mapped[str | None] = mapped_column(String(120), nullable=True, unique=True)
    failure: Mapped[str | None] = mapped_column(String(200), nullable=True)
    issued_by: Mapped[int | None] = mapped_column(ForeignKey("staff.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = created_at_column()


class StripeEvent(Base):
    """Every webhook event id already handled. Stripe retries and may send duplicates; an id seen twice is skipped."""

    __tablename__ = "stripe_events"

    id: Mapped[str] = mapped_column(String(120), primary_key=True)  # evt_...
    type: Mapped[str] = mapped_column(String(80))
    received_at: Mapped[datetime] = created_at_column()
    outcome: Mapped[str] = mapped_column(String(12), default="processed")  # processed | ignored
