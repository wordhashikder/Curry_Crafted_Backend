"""Orders and their line items."""

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    reference: Mapped[str] = mapped_column(String(20), unique=True, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(80), unique=True)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(200))
    phone: Mapped[str] = mapped_column(String(30))
    address_line1: Mapped[str] = mapped_column(String(160), default="")
    address_line2: Mapped[str] = mapped_column(String(160), default="")
    address_city: Mapped[str] = mapped_column(String(80), default="")
    address_postcode: Mapped[str] = mapped_column(String(10), default="")
    status: Mapped[str] = mapped_column(String(30), index=True)
    payment_status: Mapped[str] = mapped_column(String(20))
    payment_mode: Mapped[str] = mapped_column(String(20))
    subtotal_pence: Mapped[int] = mapped_column(Integer)
    promo_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    discount_pence: Mapped[int] = mapped_column(Integer, default=0)
    reward_points_redeemed: Mapped[int] = mapped_column(Integer, default=0)
    reward_discount_pence: Mapped[int] = mapped_column(Integer, default=0)
    chilled_delivery_pence: Mapped[int] = mapped_column(Integer, default=0)
    frozen_delivery_pence: Mapped[int] = mapped_column(Integer, default=0)
    total_pence: Mapped[int] = mapped_column(Integer)
    points_earned: Mapped[int] = mapped_column(Integer, default=0)
    chilled_date: Mapped[str | None] = mapped_column(String(10), nullable=True, index=True)
    chilled_slot_id: Mapped[str | None] = mapped_column(String(20), nullable=True)
    chilled_slot_label: Mapped[str | None] = mapped_column(String(120), nullable=True)
    fulfilment: Mapped[str] = mapped_column(String(12), default="delivery")
    collection_date: Mapped[str | None] = mapped_column(String(10), nullable=True, index=True)
    collection_slot_id: Mapped[str | None] = mapped_column(String(20), nullable=True)
    collection_slot_label: Mapped[str | None] = mapped_column(String(120), nullable=True)
    frozen_dispatch_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    frozen_estimate: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Kitchen workflow, kept beside (not inside) the order status: awaiting | in_progress | packed.
    packing_status: Mapped[str] = mapped_column(String(12), default="awaiting", server_default="awaiting")
    refunded_pence: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # money returned so far (Stripe refunds)


class ProductionRun(Base):
    """Where the kitchen is with a day's production: planned | in_progress | completed | on_hold. No row means planned."""

    __tablename__ = "production_runs"

    day: Mapped[str] = mapped_column(String(10), primary_key=True)  # YYYY-MM-DD
    status: Mapped[str] = mapped_column(String(12))
    updated_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class OrderItem(Base):
    __tablename__ = "order_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(10))  # product | bundle
    ref_id: Mapped[int] = mapped_column(Integer)
    variant_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    name: Mapped[str] = mapped_column(String(160))
    image: Mapped[str] = mapped_column(Text, default="")
    range: Mapped[str] = mapped_column(String(10))
    variant_label: Mapped[str | None] = mapped_column(String(120), nullable=True)
    quantity: Mapped[int] = mapped_column(Integer)
    unit_price_pence: Mapped[int] = mapped_column(Integer)
    line_total_pence: Mapped[int] = mapped_column(Integer)
    contents: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB, nullable=True)
