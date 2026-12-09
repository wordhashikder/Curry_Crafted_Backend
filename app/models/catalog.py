"""Catalogue and delivery rules: products, bundles, postcodes, promo codes."""

from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class Product(Base):
    __tablename__ = "products"

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(160))
    range: Mapped[str] = mapped_column(String(10), default="both")  # chilled | frozen | both
    category: Mapped[str] = mapped_column(String(40), index=True)
    short_description: Mapped[str] = mapped_column(Text, default="")
    description: Mapped[str] = mapped_column(Text, default="")
    image: Mapped[str] = mapped_column(Text, default="")
    gallery: Mapped[list[str]] = mapped_column(JSONB, default=list)
    variants: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    dietary: Mapped[list[str]] = mapped_column(JSONB, default=list)
    spice_level: Mapped[int] = mapped_column(Integer, default=0)
    ingredients: Mapped[str] = mapped_column(Text, default="")
    allergens: Mapped[list[str]] = mapped_column(JSONB, default=list)
    may_contain: Mapped[list[str]] = mapped_column(JSONB, default=list)
    nutrition: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    storage: Mapped[str] = mapped_column(Text, default="")
    preparation: Mapped[list[str]] = mapped_column(JSONB, default=list)
    servings: Mapped[str] = mapped_column(String(80), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    in_stock: Mapped[bool] = mapped_column(Boolean, default=True)
    max_per_order: Mapped[int] = mapped_column(Integer, default=12)
    popularity: Mapped[int] = mapped_column(Integer, default=0)
    featured: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Products module (admin). "in_stock" above is the Availability setting (available / unavailable);
    # "preparation" holds the reheating instructions, one step per line; variants[0] holds the price and portion label.
    sku: Mapped[str | None] = mapped_column(String(40), unique=True, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="published")  # draft | pending_review | approved | published
    image_alt: Mapped[str] = mapped_column(Text, default="")
    bestseller: Mapped[bool] = mapped_column(Boolean, default=False)
    related: Mapped[list[int]] = mapped_column(JSONB, default=list)  # product ids
    addons: Mapped[list[int]] = mapped_column(JSONB, default=list)  # product ids
    stock_tracked: Mapped[bool] = mapped_column(Boolean, default=False)
    stock_qty: Mapped[int] = mapped_column(Integer, default=0)
    low_stock_at: Mapped[int] = mapped_column(Integer, default=5)
    allergen_notes: Mapped[str] = mapped_column(Text, default="")


class DeletedProduct(Base):
    """Slugs of permanently deleted products, so the start-up seed never brings a deleted catalogue product back."""

    __tablename__ = "deleted_products"

    slug: Mapped[str] = mapped_column(String(120), primary_key=True)
    name: Mapped[str] = mapped_column(String(160))
    deleted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    deleted_by: Mapped[int | None] = mapped_column(Integer, nullable=True)  # staff id (kept if the staff account goes)


class Bundle(Base):
    __tablename__ = "bundles"

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(160))
    tagline: Mapped[str] = mapped_column(String(160), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    image: Mapped[str] = mapped_column(Text, default="")
    range: Mapped[str] = mapped_column(String(10))
    serves: Mapped[str] = mapped_column(String(80), default="")
    mains_count: Mapped[int] = mapped_column(Integer)
    sides_count: Mapped[int] = mapped_column(Integer)
    price_pence: Mapped[int] = mapped_column(Integer)
    original_price_pence: Mapped[int] = mapped_column(Integer, default=0)
    config: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class ChilledPostcode(Base):
    __tablename__ = "chilled_postcodes"

    prefix: Mapped[str] = mapped_column(String(8), primary_key=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class FrozenRestriction(Base):
    __tablename__ = "frozen_restrictions"

    id: Mapped[int] = mapped_column(primary_key=True)
    prefix: Mapped[str] = mapped_column(String(8), unique=True)
    kind: Mapped[str] = mapped_column(String(20))  # excluded | surcharge
    surcharge_pence: Mapped[int] = mapped_column(Integer, default=0)
    note: Mapped[str] = mapped_column(Text, default="")


class PromoCode(Base):
    __tablename__ = "promo_codes"

    code: Mapped[str] = mapped_column(String(40), primary_key=True)
    kind: Mapped[str] = mapped_column(String(10))  # percent | fixed
    value: Mapped[int] = mapped_column(Integer)
    min_spend_pence: Mapped[int] = mapped_column(Integer, default=0)
    description: Mapped[str] = mapped_column(Text, default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
