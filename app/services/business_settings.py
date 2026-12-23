"""Admin Business Settings: one place to see and change the business-wide configuration.

General (contact details shown on the website), Collection, Commercial (guest checkout), Loyalty (reward rules, shared with the
Loyalty page) and a read-only Integrations tab that shows what is connected WITHOUT ever returning a secret. Delivery and the
Frozen range are managed where they already live (Delivery Management, the sidebar switch) and are summarised here.
Saves change only the keys listed here; every other part of store_config is kept exactly as it was.
"""

from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import text as sql_text

from app.core.config import get_settings
from app.core.context import Ctx
from app.core.http import invalid_fields
from app.models import SiteSetting, Staff
from app.services import audit, delivery_settings, loyalty_admin, mailer, media, stripe_client
from app.services.delivery_settings import load_row
from app.services.settings import STORE_CONFIG_KEY, read_frozen_state, write_setting
from app.utils.coerce import EMAIL_RE, js_trim, whole
from app.utils.dates import iso

# Social profiles shown in the website footer: key -> (label, the domains a link for it may point to). A link is optional; a blank one
# is not shown. Only https links on the platform's own domain are accepted, so a typo or a wrong paste cannot put a stray link on the site.
SOCIAL_PLATFORMS: dict[str, tuple[str, tuple[str, ...]]] = {
    "facebook": ("Facebook", ("facebook.com", "fb.com", "fb.me")),
    "instagram": ("Instagram", ("instagram.com",)),
    "tiktok": ("TikTok", ("tiktok.com",)),
    "x": ("X", ("x.com", "twitter.com")),
    "youtube": ("YouTube", ("youtube.com", "youtu.be")),
}
SOCIAL_MAX_LEN = 300


def _social(config: dict[str, Any]) -> dict[str, str]:
    saved = config.get("contact", {}).get("social")
    saved = saved if isinstance(saved, dict) else {}
    return {k: v if isinstance(v := saved.get(k), str) else "" for k in SOCIAL_PLATFORMS}


def _clean_social_url(key: str, raw: Any) -> str:
    """The tidy https link for one platform, "" when left blank. Raises ValueError with a message the admin can act on."""
    label, domains = SOCIAL_PLATFORMS[key]
    v = js_trim(raw) if isinstance(raw, str) else ""
    if not v:
        return ""
    if len(v) > SOCIAL_MAX_LEN or any(ch.isspace() for ch in v):
        raise ValueError(f"Enter the {label} link without spaces, up to {SOCIAL_MAX_LEN} characters.")
    if "://" not in v:
        v = f"https://{v}"
    try:
        parts = urlsplit(v)
        host = (parts.hostname or "").lower()
        _ = parts.port  # raises ValueError for a malformed port
    except ValueError:
        raise ValueError(f"Enter a valid {label} link, for example https://www.{domains[0]}/yourpage.") from None
    if parts.scheme != "https" or parts.username or parts.password or not host:
        raise ValueError(f"Enter a secure {label} link that starts with https://")
    if not any(host == d or host.endswith(f".{d}") for d in domains):
        raise ValueError(f"That is not a {label} address. It should be on {domains[0]}.")
    return parts._replace(fragment="").geturl()


def _general(config: dict[str, Any]) -> dict[str, Any]:
    c = config.get("contact", {})
    s = get_settings()
    return {"email": c.get("email", ""), "phone": c.get("phone", ""), "address": c.get("address", ""), "hours": c.get("hours", ""), "social": _social(config), "website": s.public_site_url or "", "currency": "GBP", "timezone": "Europe/London"}


def _collection(config: dict[str, Any]) -> dict[str, Any]:
    c = config.get("collection", {})
    loc = c.get("location", {})
    return {
        "enabled": bool(c.get("enabled")),
        "minOrderPence": c.get("minOrderPence", 0),
        "leadHours": c.get("leadHours", 0),
        "capacityPerSlot": c.get("capacityPerSlot", 0),
        "slots": [{"id": s["id"], "label": s["label"]} for s in c.get("slots", [])],
        "weekdays": sorted(c.get("collectionWeekdays", [])),
        "location": {"name": loc.get("name", ""), "instructions": loc.get("instructions", "")},
    }


async def overview(ctx: Ctx) -> dict[str, Any]:
    config = ctx.config
    row = await ctx.session.get(SiteSetting, STORE_CONFIG_KEY)
    delivery = delivery_settings.read(config, row)
    database_ok = True
    try:
        await ctx.session.execute(sql_text("SELECT 1"))
    except Exception:  # noqa: BLE001
        database_ok = False
    s = get_settings()
    return {
        "general": _general(config),
        "delivery": delivery,
        "collection": _collection(config),
        "products": {"frozen": await read_frozen_state(ctx.session)},
        "commercial": {"guestCheckout": bool(config.get("guestCheckout"))},
        "loyalty": loyalty_admin.read_rules(config),
        "integrations": [
            {"key": "stripe", "name": "Stripe payments", "connected": stripe_client.enabled(), "detail": {"off": "Not connected: the shop uses the test-card demo checkout.", "test": "Connected in TEST mode: no real money moves.", "live": "Connected in LIVE mode."}[stripe_client.mode()]},
            {"key": "webhook", "name": "Stripe webhook", "connected": stripe_client.webhook_ready(), "detail": "Signed events confirm payments and refunds." if stripe_client.webhook_ready() else "STRIPE_WEBHOOK_SECRET is not set: payments are only confirmed when the customer returns to the site."},
            {"key": "cloudinary", "name": "Image uploads (Cloudinary)", "connected": media.configured(), "detail": "Product and bundle images upload to Cloudinary." if media.configured() else "CLOUDINARY_URL is not set."},
            {"key": "email", "name": "Email (SMTP)", "connected": mailer.configured(), "detail": "Password-reset and staff invitation emails are sent." if mailer.configured() else "SMTP is not configured: no emails are sent."},
            {"key": "database", "name": "Database", "connected": database_ok, "detail": "PostgreSQL is reachable." if database_ok else "The database could not be reached."},
            {"key": "sites", "name": "Website addresses", "connected": bool(s.public_site_url and s.dashboard_url), "detail": "PUBLIC_SITE_URL and DASHBOARD_URL are set." if (s.public_site_url and s.dashboard_url) else "PUBLIC_SITE_URL / DASHBOARD_URL are not both set."},
        ],
        "webhookPath": "/api/v1/stripe/webhook",
        "updatedAt": iso(row.updated_at) if row and row.updated_at else None,
        "updatedBy": row.updated_by if row else None,
    }


def _text(body: dict[str, Any], key: str, label: str, lo: int, hi: int, fields: dict[str, str], out: dict[str, Any], dest: str | None = None) -> None:
    v = js_trim(body[key]) if isinstance(body.get(key), str) else ""
    if not lo <= len(v) <= hi:
        fields[key] = f"{label} must be {lo}-{hi} characters." if lo else f"{label} can be up to {hi} characters."
    out[dest or key] = v


async def _save(ctx: Ctx, staff: Staff, tab: str, updates: dict[str, Any]) -> None:
    row = await load_row(ctx, lock=True)
    config = dict(row.value)
    before = {k: config.get(k) for k in updates}
    for key, value in updates.items():
        config[key] = {**config[key], **value} if isinstance(value, dict) and isinstance(config.get(key), dict) else value
    await write_setting(ctx.session, STORE_CONFIG_KEY, config, staff.name)
    audit.record(ctx, staff.id, f"settings.{tab}", None, {"before": before, "after": {k: config.get(k) for k in updates}})


async def save_general(ctx: Ctx, staff: Staff, body: dict[str, Any]) -> dict[str, Any]:
    fields: dict[str, str] = {}
    out: dict[str, Any] = {}
    email = js_trim(body["email"]).lower() if isinstance(body.get("email"), str) else ""
    if not EMAIL_RE.match(email) or len(email) > 200:
        fields["email"] = "Enter a valid public email address."
    out["email"] = email
    _text(body, "phone", "Phone", 3, 60, fields, out)
    _text(body, "address", "Address", 3, 300, fields, out)
    _text(body, "hours", "Customer care hours", 3, 200, fields, out)
    # Social links are optional in the request so an older form that does not send them leaves the saved links untouched.
    if "social" in body:
        sent = body["social"]
        if not isinstance(sent, dict):
            fields["social"] = "Social links must be sent as a list of links."
        else:
            social: dict[str, str] = {}
            for key in SOCIAL_PLATFORMS:
                try:
                    social[key] = _clean_social_url(key, sent.get(key))
                except ValueError as e:
                    fields[key] = str(e)
            out["social"] = social
    if fields:
        raise invalid_fields(fields)
    await _save(ctx, staff, "general", {"contact": out})
    return {"general": {**_general(ctx.config), **out, "social": out.get("social", _social(ctx.config))}}


async def save_collection(ctx: Ctx, staff: Staff, body: dict[str, Any]) -> dict[str, Any]:
    fields: dict[str, str] = {}
    out: dict[str, Any] = {}
    if not isinstance(body.get("enabled"), bool):
        fields["enabled"] = "Choose on or off."
    out["enabled"] = body.get("enabled")
    for key, label, lo, hi in (("minOrderPence", "Minimum order", 0, 1_000_000), ("leadHours", "Lead time", 0, 720), ("capacityPerSlot", "Capacity per slot", 1, 1000)):
        n = whole(body.get(key)) if not isinstance(body.get(key), bool) else None
        if n is None or not lo <= n <= hi:
            fields[key] = f"{label} must be between {lo:,} and {hi:,}."
        out[key] = n
    loc = body.get("location") if isinstance(body.get("location"), dict) else {}
    name = js_trim(loc["name"]) if isinstance(loc.get("name"), str) else ""
    instructions = js_trim(loc["instructions"]) if isinstance(loc.get("instructions"), str) else ""
    if not 2 <= len(name) <= 120:
        fields["location.name"] = "Collection point name must be 2-120 characters."
    if len(instructions) > 400:
        fields["location.instructions"] = "Instructions can be up to 400 characters."
    if fields:
        raise invalid_fields(fields)
    current = ctx.config.get("collection", {})
    out["location"] = {**current.get("location", {}), "name": name, "instructions": instructions}
    await _save(ctx, staff, "collection", {"collection": out})
    return {"collection": _collection({"collection": {**current, **out}})}


async def save_commercial(ctx: Ctx, staff: Staff, body: dict[str, Any]) -> dict[str, Any]:
    guest = body.get("guestCheckout")
    if not isinstance(guest, bool):
        raise invalid_fields({"guestCheckout": "Choose on or off."})
    await _save(ctx, staff, "commercial", {"guestCheckout": guest})
    return {"commercial": {"guestCheckout": guest}}
