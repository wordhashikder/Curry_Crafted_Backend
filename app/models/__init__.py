"""All tables, imported here so Alembic and the app see the complete metadata."""

from app.models.admin import AuditLog, MediaAsset, PasswordReset, SiteSetting, Staff, StaffSession
from app.models.base import Base
from app.models.catalog import Bundle, ChilledPostcode, DeletedProduct, FrozenRestriction, Product, PromoCode
from app.models.content import ContactMessage, NewsletterSubscriber
from app.models.customer import Address, Customer, CustomerSession, Referral, RewardTransaction
from app.models.engagement import CustomerNotification, GroupOrder, GroupOrderLine, GroupOrderMember, MealPlan, OrderReview
from app.models.order import Order, OrderItem

__all__ = [
    "Address",
    "AuditLog",
    "Base",
    "Bundle",
    "ChilledPostcode",
    "ContactMessage",
    "Customer",
    "CustomerNotification",
    "CustomerSession",
    "DeletedProduct",
    "FrozenRestriction",
    "GroupOrder",
    "GroupOrderLine",
    "GroupOrderMember",
    "MealPlan",
    "MediaAsset",
    "NewsletterSubscriber",
    "Order",
    "OrderItem",
    "OrderReview",
    "PasswordReset",
    "Product",
    "PromoCode",
    "Referral",
    "RewardTransaction",
    "SiteSetting",
    "Staff",
    "StaffSession",
]
