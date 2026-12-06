"""Staff roles and what each admin capability requires.

Only the Super Admin account exists today. Other roles are defined so new staff can be added later; give a
role a capability by adding it to the set below.
"""

SUPER_ADMIN = "Super Admin"
ROLES = [SUPER_ADMIN, "Operations Manager", "Product Manager", "Finance Manager", "Content Manager", "Marketing Manager", "Support Staff", "Order Manager"]

VIEW_DASHBOARD = "view_dashboard"
MANAGE_SETTINGS = "manage_settings"
MANAGE_MEDIA = "manage_media"

CAPABILITIES: dict[str, set[str]] = {
    VIEW_DASHBOARD: set(ROLES),
    MANAGE_SETTINGS: {SUPER_ADMIN},
    MANAGE_MEDIA: {SUPER_ADMIN},
}


def allowed(role: str, capability: str) -> bool:
    return role in CAPABILITIES.get(capability, set())
