"""Admin Bundles module: meal deals, multipacks and boxes, including the build-your-bundle steps customers complete.

A bundle has either a structured `config` (fixed items, ordered steps with included dishes and paid upgrades, optional
paid add-ons) or, for the older frozen bundles, just a number of mains and sides. The storefront reads the same rows
(app/services/catalog.get_bundles), so a saved change is live on its next request. Prices are in pence and are only ever
calculated by the backend. A bundle with no price yet (price TBC) can be saved but not switched on.
"""

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import Ctx
from app.core.http import ApiError, invalid_fields
from app.models import Bundle, MealPlanOffering, Product, Staff
from app.services import audit
from app.utils.coerce import js_trim, whole
from app.utils.slug import slugify

MAX_PENCE = 100_000  # £1,000: a sanity limit against a mistyped amount
MAX_STEPS, MAX_ADDONS, MAX_FIXED, MAX_OPTIONS = 8, 6, 12, 40
RANGES = ("chilled", "frozen")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,29}$")
IMAGE_RE = re.compile(r"^(https://res\.cloudinary\.com/[A-Za-z0-9_-]+/(image|video)/upload/[^\s\"'<>]+|/images/[A-Za-z0-9/_.-]+)$")


def _pence(value: Any, low: int = 0) -> int | None:
    n = whole(value)
    return n if n is not None and low <= n <= MAX_PENCE else None


def components(cfg: dict[str, Any] | None, names: dict[str, str]) -> list[dict[str, Any]]:
    """The dishes that always come in the bundle, for the kitchen's production view."""
    return [{"name": f.get("label") or names.get(f.get("slug", ""), f.get("slug", "")), "qty": int(f.get("qty", 1))} for f in (cfg or {}).get("fixedItems") or []]


def structure(b: Bundle, names: dict[str, str]) -> list[dict[str, Any]]:
    """One line per customer choice: what they pick, how many, and the paid upgrades."""
    cfg = b.config or {}
    out: list[dict[str, Any]] = []
    for st in cfg.get("steps") or []:
        ups = [{"name": names.get(u.get("slug", ""), u.get("slug", "")), "surchargePence": int(u.get("surchargePence", 0))} for u in st.get("upgradeOptions") or []]
        out.append({"title": st.get("title", ""), "requiredQty": int(st.get("requiredQty", 1)), "options": len(st.get("includedSlugs") or []) + len(ups), "upgrades": ups})
    for ad in cfg.get("addons") or []:
        out.append(
            {
                "title": ad.get("title", ""),
                "requiredQty": int(ad.get("requiredQty", 1)),
                "options": len(ad.get("eligibleSlugs") or []),
                "upgrades": [],
                "addonPence": int(ad.get("pricePence", 0)),
            }
        )
    return out


def dto(b: Bundle, names: dict[str, str], frozen_enabled: bool) -> dict[str, Any]:
    return {
        "id": b.id,
        "slug": b.slug,
        "name": b.name,
        "tagline": b.tagline or "",
        "description": b.description,
        "image": b.image,
        "range": b.range,
        "serves": b.serves,
        "mainsCount": b.mains_count,
        "sidesCount": b.sides_count,
        "pricePence": b.price_pence,
        "originalPricePence": b.original_price_pence,
        "savePence": max(0, b.original_price_pence - b.price_pence) if b.original_price_pence > 0 and b.price_pence > 0 else 0,
        "priceTbc": b.price_pence <= 0,
        "sortOrder": b.sort_order,
        "active": b.active,
        "structured": bool(b.config),
        "config": b.config or None,
        "components": components(b.config, names),
        "structure": structure(b, names),
        "live": bool(b.active and b.price_pence > 0 and (b.range == "chilled" or frozen_enabled)),
    }


async def product_index(session: AsyncSession) -> dict[str, Product]:
    return {p.slug: p for p in (await session.scalars(select(Product))).all()}


async def list_all(ctx: Ctx) -> dict[str, Any]:
    products = await product_index(ctx.session)
    names = {slug: p.name for slug, p in products.items()}
    rows = (await ctx.session.scalars(select(Bundle).order_by(Bundle.sort_order, Bundle.id))).all()
    return {
        "bundles": [dto(b, names, ctx.frozen_enabled) for b in rows],
        "products": [{"slug": p.slug, "name": p.name, "range": p.range, "category": p.category} for p in sorted(products.values(), key=lambda p: p.name)],
        "frozenRangeEnabled": ctx.frozen_enabled,
    }


async def get(session: AsyncSession, bundle_id: int, *, lock: bool = False) -> Bundle:
    stmt = select(Bundle).where(Bundle.id == bundle_id)
    if lock:
        stmt = stmt.with_for_update()
    b = await session.scalar(stmt)
    if not b:
        raise ApiError("That bundle no longer exists.", 404)
    return b


# ---------------------------------------------------------------- validation


def _slugs(raw: Any, products: dict[str, Product], range_: str, label: str, fields: dict[str, str], key: str) -> list[str]:
    out: list[str] = []
    for slug in raw if isinstance(raw, list) else []:
        p = products.get(slug) if isinstance(slug, str) else None
        if not p:
            fields[key] = f"{label}: a chosen dish no longer exists."
            return []
        if p.range not in (range_, "both"):
            fields[key] = f"{label}: {p.name} is not a {range_} dish. A bundle can't mix chilled and frozen."
            return []
        if slug not in out:
            out.append(slug)
    return out


def _config(raw: Any, products: dict[str, Product], range_: str, fields: dict[str, str]) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        fields["config"] = "The bundle structure isn't valid."
        return None
    fixed_in, steps_in, addons_in = raw.get("fixedItems") or [], raw.get("steps") or [], raw.get("addons") or []
    if not (isinstance(fixed_in, list) and isinstance(steps_in, list) and isinstance(addons_in, list)):
        fields["config"] = "The bundle structure isn't valid."
        return None
    if len(fixed_in) > MAX_FIXED or len(steps_in) > MAX_STEPS or len(addons_in) > MAX_ADDONS:
        fields["config"] = f"Use at most {MAX_FIXED} included dishes, {MAX_STEPS} steps and {MAX_ADDONS} add-ons."
        return None

    fixed: list[dict[str, Any]] = []
    for i, f in enumerate(fixed_in):
        slug = f.get("slug") if isinstance(f, dict) else None
        qty = whole(f.get("qty")) if isinstance(f, dict) else None
        if not isinstance(slug, str) or not _slugs([slug], products, range_, "Included dishes", fields, "config") or qty is None or not 1 <= qty <= 20:
            fields.setdefault("config", f"Included dish {i + 1} needs a dish and a quantity from 1 to 20.")
            return None
        label = js_trim(f["label"])[:60] if isinstance(f.get("label"), str) else ""
        fixed.append({"slug": slug, "label": label or products[slug].name, "qty": qty})

    steps: list[dict[str, Any]] = []
    used: set[str] = set()
    for i, st in enumerate(steps_in):
        if not isinstance(st, dict):
            fields["config"] = "The bundle structure isn't valid."
            return None
        title = js_trim(st["title"]) if isinstance(st.get("title"), str) else ""
        qty = whole(st.get("requiredQty"))
        if not 1 <= len(title) <= 80 or qty is None or not 1 <= qty <= 20:
            fields["config"] = f"Step {i + 1} needs a title and a number to choose from 1 to 20."
            return None
        sid = st.get("id") if isinstance(st.get("id"), str) and ID_RE.match(st["id"]) else slugify(title, f"step-{i + 1}", 30)
        while sid in used:
            sid = f"{sid[:26]}-{i + 1}"
        used.add(sid)
        included = _slugs(st.get("includedSlugs"), products, range_, title, fields, "config")
        upgrades: list[dict[str, Any]] = []
        for u in st.get("upgradeOptions") or []:
            slug = u.get("slug") if isinstance(u, dict) else None
            sur = _pence(u.get("surchargePence")) if isinstance(u, dict) else None
            if not isinstance(slug, str) or not _slugs([slug], products, range_, title, fields, "config") or sur is None or slug in included:
                fields.setdefault("config", f"{title}: every upgrade needs a dish that isn't already included, and a price.")
                return None
            upgrades.append({"slug": slug, "surchargePence": sur})
        if "config" in fields:
            return None
        if not included and not upgrades:
            fields["config"] = f"{title}: choose at least one dish."
            return None
        steps.append(
            {
                "id": sid,
                "title": title,
                "subtitle": js_trim(st["subtitle"])[:160] if isinstance(st.get("subtitle"), str) else "",
                "requiredQty": qty,
                "includedSlugs": included,
                "upgradeOptions": upgrades,
            }
        )

    addons: list[dict[str, Any]] = []
    for i, ad in enumerate(addons_in):
        if not isinstance(ad, dict):
            fields["config"] = "The bundle structure isn't valid."
            return None
        title = js_trim(ad["title"]) if isinstance(ad.get("title"), str) else ""
        qty, price, was = whole(ad.get("requiredQty")), _pence(ad.get("pricePence")), _pence(ad.get("originalPricePence"))
        if not 1 <= len(title) <= 80 or qty is None or not 1 <= qty <= 20 or price is None or was is None:
            fields["config"] = f"Add-on {i + 1} needs a title, a quantity and prices."
            return None
        aid = ad.get("id") if isinstance(ad.get("id"), str) and ID_RE.match(ad["id"]) else slugify(title, f"addon-{i + 1}", 30)
        while aid in used:
            aid = f"{aid[:26]}-{i + 1}"
        used.add(aid)
        eligible = _slugs(ad.get("eligibleSlugs"), products, range_, title, fields, "config")
        if "config" in fields:
            return None
        if not eligible:
            fields["config"] = f"{title}: choose at least one dish."
            return None
        addons.append({"id": aid, "title": title, "pricePence": price, "originalPricePence": was, "requiredQty": qty, "eligibleSlugs": eligible})
    return {"fixedItems": fixed, "steps": steps, "addons": addons}


async def parse(session: AsyncSession, body: dict[str, Any], existing: Bundle | None) -> dict[str, Any]:
    fields: dict[str, str] = {}
    name = js_trim(body["name"]) if isinstance(body.get("name"), str) else ""
    others = (await session.scalars(select(Bundle))).all()
    if not 2 <= len(name) <= 160:
        fields["name"] = "Enter the bundle name."
    elif any(o.name.lower() == name.lower() and (not existing or o.id != existing.id) for o in others):
        fields["name"] = "Another bundle already has this name."
    range_ = body.get("range")
    if range_ not in RANGES:
        fields["range"] = "Choose Chilled or Frozen."
        range_ = existing.range if existing else "chilled"
    elif existing and existing.range != range_:
        fields["range"] = "A bundle's range can't be changed after it is created."
    price = _pence(body.get("pricePence"))
    if price is None:
        fields["pricePence"] = "Enter a price from £0 to £1,000 (£0 means price to be confirmed)."
        price = 0
    was = _pence(body.get("originalPricePence"))
    if was is None:
        fields["originalPricePence"] = "Enter the price before savings from £0 to £1,000 (£0 if none)."
        was = 0
    elif was and price and was < price:
        fields["originalPricePence"] = "The price before savings can't be lower than the bundle price."
    mains, sides = whole(body.get("mainsCount")), whole(body.get("sidesCount"))
    if mains is None or not 0 <= mains <= 30:
        fields["mainsCount"] = "Enter the number of mains (0 to 30)."
    if sides is None or not 0 <= sides <= 40:
        fields["sidesCount"] = "Enter the number of sides (0 to 40)."
    order = whole(body.get("sortOrder"))
    if order is None or not 0 <= order <= 999:
        fields["sortOrder"] = "Enter a display order from 0 to 999."
    image = js_trim(body["image"]) if isinstance(body.get("image"), str) else (existing.image if existing else "")
    if image and not IMAGE_RE.match(image):
        fields["image"] = "Upload the picture again, or use a picture already on the website."
    tagline = js_trim(body["tagline"])[:160] if isinstance(body.get("tagline"), str) else ""
    description = js_trim(body["description"])[:600] if isinstance(body.get("description"), str) else ""
    serves = js_trim(body["serves"])[:80] if isinstance(body.get("serves"), str) else ""
    products = await product_index(session)
    config = _config(body.get("config"), products, range_ if isinstance(range_, str) else "chilled", fields)
    if fields:
        raise invalid_fields(fields)
    return {
        "name": name,
        "tagline": tagline,
        "description": description,
        "image": image,
        "range": range_,
        "serves": serves,
        "mains_count": mains,
        "sides_count": sides,
        "price_pence": price,
        "original_price_pence": was,
        "sort_order": order,
        "config": config,
    }


async def create(ctx: Ctx, staff: Staff, body: dict[str, Any]) -> Bundle:
    values = await parse(ctx.session, body, None)
    base = slugify(values["name"], "bundle", 100)
    slug, n = base, 2
    while await ctx.session.scalar(select(Bundle.id).where(Bundle.slug == slug)):
        slug, n = f"{base}-{n}", n + 1
    b = Bundle(slug=slug, active=False, **values)  # new bundles start hidden: switch on once checked
    ctx.session.add(b)
    await ctx.session.flush()
    audit.record(ctx, staff.id, "bundles.create", b.slug, {"name": b.name, "pricePence": b.price_pence})
    return b


async def update(ctx: Ctx, staff: Staff, bundle_id: int, body: dict[str, Any]) -> Bundle:
    b = await get(ctx.session, bundle_id, lock=True)
    values = await parse(ctx.session, body, b)
    if b.active and values["price_pence"] <= 0:
        raise invalid_fields({"pricePence": "This bundle is on the website, so it needs a price. Deactivate it first to set the price to TBC."})
    diff = {k: {"from": getattr(b, k), "to": v} for k, v in values.items() if getattr(b, k) != v and k != "config"}
    if (b.config or None) != values["config"]:
        diff["config"] = {"changed": True}
    for k, v in values.items():
        setattr(b, k, v)
    audit.record(ctx, staff.id, "bundles.update", b.slug, diff)
    return b


async def set_active(ctx: Ctx, staff: Staff, bundle_id: int, active: bool) -> Bundle:
    b = await get(ctx.session, bundle_id, lock=True)
    if active and b.price_pence <= 0:
        raise ApiError("Set a price before switching this bundle on. Bundles with a price to be confirmed stay hidden.", 409)
    if b.active != active:
        b.active = active
        audit.record(ctx, staff.id, "bundles.activate" if active else "bundles.deactivate", b.slug, {"name": b.name})
        if not active:
            # A plan offering linked to a hidden bundle is switched off with it, so it can't be sold half-configured.
            for o in (await ctx.session.scalars(select(MealPlanOffering).where(MealPlanOffering.bundle_id == b.id, MealPlanOffering.active.is_(True)))).all():
                o.active = False
                o.updated_at = ctx.now
                audit.record(ctx, staff.id, "meal_plans.deactivate", str(o.id), {"name": o.name, "because": f"bundle {b.slug} was deactivated"})
    return b
