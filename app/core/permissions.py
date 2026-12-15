"""Staff roles and what each admin capability requires.

The Super Admin creates other staff on the Staff & Roles page. Give a role a capability by adding it to the set below.
"""

SUPER_ADMIN = "Super Admin"
ROLES = [SUPER_ADMIN, "Operations Manager", "Product Manager", "Finance Manager", "Content Manager", "Marketing Manager", "Support Staff", "Order Manager"]

VIEW_DASHBOARD = "view_dashboard"
MANAGE_SETTINGS = "manage_settings"
MANAGE_MEDIA = "manage_media"
MANAGE_PRODUCTS = "manage_products"  # view, create, edit, activate / deactivate, upload product images
DELETE_PRODUCTS = "delete_products"  # permanent deletion
MANAGE_REVIEWS = "manage_reviews"  # read customer reviews and approve / reject them
MANAGE_CATALOGUE = "manage_catalogue"  # categories, bundles and meal plan offerings
MANAGE_ORDERS = "manage_orders"  # orders, group orders, production, packing and delivery operations
MANAGE_SUBSCRIPTIONS = "manage_subscriptions"  # view customer subscriptions, pause / resume / skip / cancel them

VIEW_CUSTOMERS = "view_customers"  # customer list, guest orders, profiles
MANAGE_CUSTOMERS = "manage_customers"  # deactivate / reactivate accounts, internal notes
MANAGE_LOYALTY = "manage_loyalty"  # loyalty and referral pages, reward rules
ADJUST_LOYALTY = "adjust_loyalty"  # manual points adjustments (Super Admin only)
MANAGE_MARKETING = "manage_marketing"  # promotions and newsletter
MANAGE_FAQS = "manage_faqs"
VIEW_PAYMENTS = "view_payments"
MANAGE_REFUNDS = "manage_refunds"  # view refunds and send money back through Stripe
VIEW_SALES_REPORTS = "view_sales_reports"
VIEW_PRODUCT_REPORTS = "view_product_reports"
VIEW_OPERATIONAL_REPORTS = "view_operational_reports"
MANAGE_STAFF = "manage_staff"

CAPABILITIES: dict[str, set[str]] = {
    VIEW_DASHBOARD: set(ROLES),
    MANAGE_SETTINGS: {SUPER_ADMIN},
    MANAGE_MEDIA: {SUPER_ADMIN},
    MANAGE_PRODUCTS: {SUPER_ADMIN, "Product Manager"},
    DELETE_PRODUCTS: {SUPER_ADMIN},
    MANAGE_REVIEWS: {SUPER_ADMIN},
    MANAGE_CATALOGUE: {SUPER_ADMIN, "Product Manager"},
    MANAGE_ORDERS: {SUPER_ADMIN, "Operations Manager", "Order Manager"},
    MANAGE_SUBSCRIPTIONS: {SUPER_ADMIN, "Operations Manager", "Order Manager"},
    VIEW_CUSTOMERS: {SUPER_ADMIN, "Operations Manager", "Order Manager", "Finance Manager", "Support Staff"},
    MANAGE_CUSTOMERS: {SUPER_ADMIN, "Operations Manager", "Support Staff"},
    MANAGE_LOYALTY: {SUPER_ADMIN, "Marketing Manager"},
    ADJUST_LOYALTY: {SUPER_ADMIN},
    MANAGE_MARKETING: {SUPER_ADMIN, "Marketing Manager"},
    MANAGE_FAQS: {SUPER_ADMIN, "Content Manager"},
    VIEW_PAYMENTS: {SUPER_ADMIN, "Finance Manager"},
    MANAGE_REFUNDS: {SUPER_ADMIN, "Finance Manager"},
    VIEW_SALES_REPORTS: {SUPER_ADMIN, "Finance Manager", "Marketing Manager"},
    VIEW_PRODUCT_REPORTS: {SUPER_ADMIN, "Finance Manager", "Product Manager"},
    VIEW_OPERATIONAL_REPORTS: {SUPER_ADMIN, "Operations Manager"},
    MANAGE_STAFF: {SUPER_ADMIN},
}

# What the permission matrix on the Staff & Roles page shows: sidebar module -> the capabilities that open it.
MODULES: list[tuple[str, str, tuple[str, ...]]] = [
    ("dashboard", "Dashboard", (VIEW_DASHBOARD,)),
    ("products", "Products", (MANAGE_PRODUCTS,)),
    ("categories", "Categories", (MANAGE_CATALOGUE,)),
    ("bundles", "Bundles", (MANAGE_CATALOGUE,)),
    ("meal-plans", "Meal Plans", (MANAGE_CATALOGUE,)),
    ("subscriptions", "Subscriptions", (MANAGE_SUBSCRIPTIONS,)),
    ("orders", "All Orders", (MANAGE_ORDERS,)),
    ("group-orders", "Group Orders", (MANAGE_ORDERS,)),
    ("production", "Production", (MANAGE_ORDERS,)),
    ("packing", "Packing Lists", (MANAGE_ORDERS,)),
    ("delivery", "Delivery Management", (MANAGE_ORDERS,)),
    ("customers", "Customer List", (VIEW_CUSTOMERS,)),
    ("guest-orders", "Guest Orders", (VIEW_CUSTOMERS,)),
    ("reviews", "Reviews", (MANAGE_REVIEWS,)),
    ("loyalty", "Loyalty", (MANAGE_LOYALTY,)),
    ("referrals", "Referrals", (MANAGE_LOYALTY,)),
    ("promotions", "Promotions", (MANAGE_MARKETING,)),
    ("newsletter", "Newsletter", (MANAGE_MARKETING,)),
    ("cms-faqs", "FAQs", (MANAGE_FAQS,)),
    ("payments", "Payments", (VIEW_PAYMENTS,)),
    ("refunds", "Refunds", (MANAGE_REFUNDS,)),
    ("reports", "Reports", (VIEW_SALES_REPORTS, VIEW_PRODUCT_REPORTS, VIEW_OPERATIONAL_REPORTS)),
    ("staff", "Staff & Roles", (MANAGE_STAFF,)),
    ("settings", "Business Settings", (MANAGE_SETTINGS,)),
]


def permission_matrix() -> dict[str, object]:
    """Module access per role, computed from CAPABILITIES so the page can never disagree with what the API enforces."""
    roles = [r for r in ROLES if r != SUPER_ADMIN]
    rows = [{"slug": slug, "label": label, "access": {r: any(allowed(r, c) for c in caps) for r in roles}} for slug, label, caps in MODULES]
    return {"roles": roles, "rows": rows}


def capabilities_for(role: str) -> list[str]:
    """Everything a staff role may do, sorted: lets the dashboard show only what the role can use."""
    return sorted(c for c, roles in CAPABILITIES.items() if role in roles)


def allowed(role: str, capability: str) -> bool:
    return role in CAPABILITIES.get(capability, set())
