"""All tables, imported here so Alembic and the app see the complete metadata."""

from app.models.admin import AuditLog, MediaAsset, PasswordReset, SiteSetting, Staff, StaffSession
from app.models.base import Base
from app.models.catalog import Bundle, Category, ChilledPostcode, DeletedProduct, FrozenRestriction, MealPlanOffering, Product, PromoCode
from app.models.content import ContactMessage, Faq, NewsletterSubscriber
from app.models.customer import Address, Customer, CustomerNote, CustomerSession, Referral, RewardTransaction
from app.models.engagement import CustomerNotification, GroupOrder, GroupOrderLine, GroupOrderMember, MealPlan, OrderReview
from app.models.order import Order, OrderItem, ProductionRun
from app.models.payments import Payment, Refund, StripeEvent

__all__ = [
    "Address",
    "AuditLog",
    "Base",
    "Bundle",
    "Category",
    "ChilledPostcode",
    "ContactMessage",
    "Customer",
    "CustomerNote",
    "CustomerNotification",
    "CustomerSession",
    "DeletedProduct",
    "Faq",
    "FrozenRestriction",
    "GroupOrder",
    "GroupOrderLine",
    "GroupOrderMember",
    "MealPlan",
    "MealPlanOffering",
    "MediaAsset",
    "NewsletterSubscriber",
    "Order",
    "OrderItem",
    "OrderReview",
    "PasswordReset",
    "Payment",
    "Product",
    "ProductionRun",
    "PromoCode",
    "Referral",
    "Refund",
    "RewardTransaction",
    "SiteSetting",
    "Staff",
    "StaffSession",
    "StripeEvent",
]
