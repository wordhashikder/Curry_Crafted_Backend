"""Customer account features: meal plans, order reviews, group orders and notifications."""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, SmallInteger, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, created_at_column


class MealPlan(Base):
    """A customer's recurring box. No billing or automatic orders behind it yet (decision D1)."""

    __tablename__ = "meal_plans"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    image: Mapped[str] = mapped_column(Text, default="")
    frequency_label: Mapped[str] = mapped_column(String(60))
    interval_days: Mapped[int] = mapped_column(Integer)
    meals: Mapped[int] = mapped_column(Integer)
    price_pence: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(12))  # active | paused | cancelled
    since: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    next_box: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OrderReview(Base):
    """One review per order, written by the customer. It stays private until staff approve it in the admin Reviews screen,
    and approved reviews only reach the website while the "homepage reviews" switch is on."""

    __tablename__ = "order_reviews"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), unique=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), index=True)
    rating: Mapped[int] = mapped_column(SmallInteger)
    headline: Mapped[str] = mapped_column(String(120))
    reflections: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)  # pending | approved | rejected
    created_at: Mapped[datetime] = created_at_column()
    moderated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    moderated_by: Mapped[str | None] = mapped_column(String(120), nullable=True)  # staff name, as site_settings.updated_by


class GroupOrder(Base):
    """A shared group order. Starting new groups is "coming soon" (decision D2); existing groups are real data."""

    __tablename__ = "group_orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    code: Mapped[str] = mapped_column(String(20), unique=True)
    status: Mapped[str] = mapped_column(String(12))  # open | completed
    member_count: Mapped[int] = mapped_column(Integer, default=1)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class GroupOrderMember(Base):
    __tablename__ = "group_order_members"

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("group_orders.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    items: Mapped[int] = mapped_column(Integer, default=0)


class GroupOrderLine(Base):
    __tablename__ = "group_order_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("group_orders.id", ondelete="CASCADE"), index=True)
    product_slug: Mapped[str] = mapped_column(String(120))
    qty: Mapped[int] = mapped_column(Integer)


class CustomerNotification(Base):
    __tablename__ = "customer_notifications"
    __table_args__ = (UniqueConstraint("customer_id", "key", name="uq_customer_notifications_customer_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(String(120))  # de-duplicates events, e.g. "order-confirmed:CC-1234"
    kind: Mapped[str] = mapped_column(String(30))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
