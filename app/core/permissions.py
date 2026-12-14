"""Staff roles and what each admin capability requires.

Only the Super Admin account exists today. Other roles are defined so new staff can be added later; give a
role a capability by adding it to the set below.
"""

SUPER_ADMIN = "Super Admin"
ROLES = [SUPER_ADMIN, "Operations Manager", "Product Manager", "Finance Manager", "Content Manager", "Marketing Manager", "Support Staff", "Order Manager"]

VIEW_DASHBOARD = "view_dashboard"
MANAGE_SETTINGS = "manage_settings"
MANAGE_MEDIA = "manage_media"
MANAGE_PRODUCTS = "manage_products"  # view, create, edit, activate / deactivate, upload product images
DELETE_PRODUCTS = "delete_products"  # permanent deletion
MANAGE_REVIEWS = "manage_reviews"  # read customer reviews and approve / reject them

CAPABILITIES: dict[str, set[str]] = {
    VIEW_DASHBOARD: set(ROLES),
    MANAGE_SETTINGS: {SUPER_ADMIN},
    MANAGE_MEDIA: {SUPER_ADMIN},
    MANAGE_PRODUCTS: {SUPER_ADMIN, "Product Manager"},
    DELETE_PRODUCTS: {SUPER_ADMIN},
    MANAGE_REVIEWS: {SUPER_ADMIN},
}


def capabilities_for(role: str) -> list[str]:
    """Everything a staff role may do, sorted: lets the dashboard show only what the role can use."""
    return sorted(c for c, roles in CAPABILITIES.items() if role in roles)


def allowed(role: str, capability: str) -> bool:
    return role in CAPABILITIES.get(capability, set())
