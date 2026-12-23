"""Admin Products module: list, filter, validate, create, update, activate / deactivate, delete and export products.

The storefront reads the same rows (app/services/catalog.py), so every change shows on the website on its next request.
A product is on the website when it is active AND its publication status is "published" (and, for frozen products,
while the Frozen range switch is on). Availability "unavailable", or tracked stock at zero, keeps it listed but not
purchasable.
"""

import csv
import io
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import Ctx
from app.core.http import ApiError, invalid_fields
from app.models import DeletedProduct, Product
from app.services import categories_admin
from app.utils.coerce import js_trim, num, whole
from app.utils.dates import iso

CATEGORIES: list[tuple[str, str]] = [
    ("chicken", "Chicken"),
    ("lamb", "Lamb"),
    ("vegetarian", "Vegetarian"),
    ("sides", "Sides"),
    ("accompaniments", "Accompaniments"),
    ("desserts", "Desserts"),
    ("drinks", "Drinks"),
]
CATEGORY_LABELS = dict(CATEGORIES)
RANGES: list[tuple[str, str]] = [("chilled", "Chilled"), ("frozen", "Frozen"), ("both", "Both")]
STATUSES: list[tuple[str, str]] = [("draft", "Draft"), ("pending_review", "Pending Review"), ("approved", "Approved"), ("published", "Published")]
STATUS_LABELS = dict(STATUSES)
# Same words the website uses for spice levels 0-3, shown there as 1-4 chillies. Stored as the index (0 = Mild).
SPICE_LABELS = ["Mild", "Medium", "Hot", "Extra Hot"]
DIETARY_OPTIONS: list[tuple[str, str]] = [
    ("vegetarian", "Vegetarian (Veg)"),
    ("non-vegetarian", "Non-Vegetarian (Non-Veg)"),
    ("not-applicable", "Not Applicable"),
]

# The 14 UK major allergens: stored key -> label shown in the admin. The website shows its own full wording.
ALLERGENS: dict[str, str] = {
    "celery": "Celery",
    "gluten": "Gluten",
    "crustaceans": "Crustaceans",
    "eggs": "Eggs",
    "fish": "Fish",
    "lupin": "Lupin",
    "milk": "Milk",
    "molluscs": "Molluscs",
    "mustard": "Mustard",
    "nuts": "Nuts",
    "peanuts": "Peanuts",
    "sesame": "Sesame",
    "soya": "Soya",
    "sulphites": "Sulphites",
}
ALLERGEN_SYNONYMS = {
    "egg": "eggs",
    "nut": "nuts",
    "tree nuts": "nuts",
    "tree nut": "nuts",
    "cereals containing gluten": "gluten",
    "wheat": "gluten",
    "crustacean": "crustaceans",
    "mollusc": "molluscs",
    "peanut": "peanuts",
    "soy": "soya",
    "soybeans": "soya",
    "sulphur dioxide": "sulphites",
    "sulfites": "sulphites",
    "dairy": "milk",
}
DIETARY_LABELS = {"vegetarian": "Vegetarian", "vegan": "Vegan", "gluten-free": "Gluten-free"}

DEFAULT_PORTION = "Pack · 500g"
# The 500g pack size applies to the individual curries only. Starters, rice, naan, sides, desserts and drinks
# have their own weights (or none), so an empty portion is stored as empty for them, never as 500g.
CURRY_CATEGORIES = ("chicken", "lamb", "vegetarian")
MAX_GALLERY = 12
IMAGE_RE = re.compile(r"^(https://res\.cloudinary\.com/[A-Za-z0-9_-]+/(image|video)/upload/[^\s\"'<>]+|/images/[A-Za-z0-9/_.-]+)$")
SKU_RE = re.compile(r"^[A-Z0-9][A-Z0-9-]{1,39}$")


# ------------------------------------------------------------------ output


def availability(p: Product) -> str:
    return "available" if p.in_stock else "unavailable"


def cover_and_gallery(p: Product) -> tuple[str, list[str]]:
    """The website's gallery starts with the cover; the admin form keeps the two apart."""
    gallery = list(p.gallery or [])
    if p.image and gallery and gallery[0] == p.image:
        gallery = gallery[1:]
    return p.image, gallery


def website_state(p: Product, frozen_enabled: bool) -> dict[str, Any]:
    """Whether customers can see and buy the product right now, and why not."""
    if not p.active:
        return {"live": False, "reason": "Deactivated"}
    if p.status != "published":
        return {"live": False, "reason": f"{STATUS_LABELS.get(p.status, p.status)}: not published"}
    if p.range == "frozen" and not frozen_enabled:
        return {"live": False, "reason": "Frozen range is switched off"}
    return {"live": True, "reason": None}


def dietary_choice(p: Product) -> str:
    """Map stored dietary list + category to the Admin Product form dropdown value."""
    if p.category in ("desserts", "drinks") or "not-applicable" in (p.dietary or []):
        return "not-applicable"
    if "vegetarian" in (p.dietary or []):
        return "vegetarian"
    return "non-vegetarian"


def admin_dto(p: Product, names: dict[int, str], frozen_enabled: bool, labels: dict[str, str] | None = None) -> dict[str, Any]:
    cover, gallery = cover_and_gallery(p)
    variant = p.variants[0] if p.variants else {}
    return {
        "id": p.id,
        "slug": p.slug,
        "sku": p.sku or "",
        "name": p.name,
        "category": p.category,
        "categoryLabel": (labels or CATEGORY_LABELS).get(p.category) or CATEGORY_LABELS.get(p.category, p.category.title()),
        "range": p.range,
        "pricePence": int(variant.get("pricePence", 0)),
        "portion": variant.get("label", ""),
        "spiceLevel": p.spice_level,
        "spiceLabel": SPICE_LABELS[p.spice_level] if 0 <= p.spice_level < len(SPICE_LABELS) else str(p.spice_level),
        "status": p.status,
        "statusLabel": STATUS_LABELS.get(p.status, p.status),
        "active": p.active,
        "availability": availability(p),
        "dietary": [DIETARY_LABELS.get(d, d.replace("-", " ").capitalize()) for d in p.dietary if d != "not-applicable" and not (d == "vegetarian" and "vegan" in p.dietary)],
        "dietaryChoice": dietary_choice(p),
        "featured": p.featured,
        "bestseller": p.bestseller,
        "shortDescription": p.short_description,
        "description": p.description,
        "image": cover,
        "imageAlt": p.image_alt,
        "gallery": gallery,
        "ingredients": p.ingredients,
        "allergens": [ALLERGENS.get(a, a) for a in p.allergens],
        "mayContain": [ALLERGENS.get(a, a) for a in (p.may_contain or [])],
        "allergenNotes": p.allergen_notes or "",
        "foodInfoVerified": bool(p.food_info_verified),
        "storage": p.storage,
        "reheat": "\n".join(p.preparation or []),
        "related": [{"id": i, "name": names[i]} for i in p.related or [] if i in names],
        "addons": [{"id": i, "name": names[i]} for i in p.addons or [] if i in names],
        "stock": {"tracked": p.stock_tracked, "qty": p.stock_qty, "lowAt": p.low_stock_at, "low": p.stock_tracked and p.stock_qty <= p.low_stock_at},
        "servings": p.servings,
        "maxPerOrder": p.max_per_order,
        "website": website_state(p, frozen_enabled),
        "createdAt": iso(p.created_at),
        "updatedAt": iso(p.updated_at) if p.updated_at else None,
    }


async def options(session: AsyncSession) -> dict[str, Any]:
    """Choices for the filters and the form, so the dashboard never hard-codes them. Categories come from the Categories module."""
    cats = await categories_admin.all_rows(session)
    return {
        "categories": [{"value": c.key, "label": c.name if c.active else f"{c.name} (inactive)", "active": c.active} for c in cats],
        "ranges": [{"value": v, "label": label} for v, label in RANGES],
        "statuses": [{"value": v, "label": label} for v, label in STATUSES],
        "spiceLevels": [{"value": i, "label": label} for i, label in enumerate(SPICE_LABELS)],
        "dietaryOptions": [{"value": v, "label": label} for v, label in DIETARY_OPTIONS],
        "availability": [{"value": "available", "label": "available"}, {"value": "unavailable", "label": "unavailable"}],
        "allergens": list(ALLERGENS.values()),
        "defaults": {"portion": DEFAULT_PORTION, "storage": "Keep refrigerated below 5°C.", "lowStockAt": 5},
    }


# ------------------------------------------------------------------ reading


async def all_products(session: AsyncSession) -> list[Product]:
    return list((await session.scalars(select(Product).order_by(Product.name, Product.id))).all())


def matches(p: Product, *, q: str = "", category: str = "", range_: str = "", state: str = "", avail: str = "") -> bool:
    if category and p.category != category:
        return False
    if range_ and p.range != range_:
        return False
    if state == "active" and not p.active:
        return False
    if state == "deactivated" and p.active:
        return False
    if avail and availability(p) != avail:
        return False
    if q:
        hay = " ".join([p.name, p.sku or "", p.slug, p.category, CATEGORY_LABELS.get(p.category, "")]).lower()
        if not all(t in hay for t in q.lower().split()):
            return False
    return True


async def get_product(session: AsyncSession, product_id: int, *, lock: bool = False) -> Product:
    stmt = select(Product).where(Product.id == product_id)
    if lock:
        stmt = stmt.with_for_update()
    p = await session.scalar(stmt)
    if not p:
        raise ApiError("That product no longer exists. It may have been deleted.", 404)
    return p


# ------------------------------------------------------------------ input


def _text(body: dict[str, Any], key: str, limit: int, fields: dict[str, str], label: str) -> str:
    value = body.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        fields[key] = f"{label} must be text."
        return ""
    value = js_trim(value.replace("\r\n", "\n"))
    if len(value) > limit:
        fields[key] = f"{label} can be up to {limit} characters."
    return value[:limit]


def _bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value in ("true", "false"):
        return value == "true"
    return None


def _items(value: Any) -> list[str]:
    """A list, or one comma separated string (as typed in the form)."""
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, list):
        return []
    return [js_trim(v) for v in value if isinstance(v, str) and js_trim(v)]


def parse_allergens(value: Any, fields: dict[str, str], key: str = "allergens") -> list[str]:
    by_label = {label.lower(): k for k, label in ALLERGENS.items()}
    out: list[str] = []
    unknown: list[str] = []
    for item in _items(value):
        low = item.lower()
        k = low if low in ALLERGENS else by_label.get(low) or ALLERGEN_SYNONYMS.get(low)
        if not k:
            unknown.append(item)
        elif k not in out:
            out.append(k)
    if unknown:
        fields[key] = f"Not one of the 14 major allergens: {', '.join(unknown)}. Use: {', '.join(ALLERGENS.values())}."
    return out


def parse_dietary(value: Any, fields: dict[str, str]) -> list[str]:
    out: list[str] = []
    for item in _items(value):
        slug = re.sub(r"[^a-z0-9]+", "-", item.lower()).strip("-")[:40]
        if slug in ("veg", "veggie", "vegetarian-veg"):
            slug = "vegetarian"
        elif slug in ("non-veg", "non-vegetarian", "non-vegetarian-non-veg"):
            return []
        elif slug in ("not-applicable", "n-a", "na"):
            return ["not-applicable"]
        elif slug in ("gluten-free", "gf", "no-gluten"):
            slug = "gluten-free"
        if slug and slug not in out:
            out.append(slug)
    # Vegan dishes are vegetarian too (the website's Veg / Non-Veg filter relies on it).
    if "vegan" in out and "vegetarian" not in out:
        out.append("vegetarian")
    if len(out) > 12:
        fields["dietary"] = "Up to 12 dietary labels."
    return out


def _image(value: Any) -> str | None:
    return value if isinstance(value, str) and IMAGE_RE.match(value) else None


def _relations(value: Any, key: str, everyone: list[Product], self_id: int | None, fields: dict[str, str]) -> list[int]:
    """Product ids, or product names as typed in the form (comma separated)."""
    by_id = {p.id: p for p in everyone}
    by_name = {p.name.lower(): p for p in everyone}
    out: list[int] = []
    unknown: list[str] = []
    raw = value if isinstance(value, list) else _items(value)
    for item in raw:
        p = by_id.get(item) if isinstance(item, int) and not isinstance(item, bool) else by_name.get(str(item).strip().lower())
        if not p:
            unknown.append(str(item))
        elif p.id != self_id and p.id not in out:
            out.append(p.id)
    if unknown:
        fields[key] = f"No product called {', '.join(unknown)}. Use the exact product names, separated by commas."
    return out[:20]


async def next_sku(session: AsyncSession, category: str) -> str:
    prefix = f"CC-{category[:3].upper()}-"
    taken = set((await session.scalars(select(Product.sku).where(Product.sku.like(f"{prefix}%")))).all())
    n = 1
    while f"{prefix}{n:03d}" in taken:
        n += 1
    return f"{prefix}{n:03d}"


async def assign_missing_skus(session: AsyncSession) -> None:
    for p in (await session.scalars(select(Product).where(Product.sku.is_(None)).order_by(Product.id))).all():
        p.sku = await next_sku(session, p.category)
        await session.flush()


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:100] or "product"


async def unique_slug(session: AsyncSession, name: str) -> str:
    base = slugify(name)
    slug, n = base, 2
    while await session.scalar(select(Product.id).where(Product.slug == slug)) or await session.get(DeletedProduct, slug):
        slug, n = f"{base}-{n}", n + 1
    return slug


async def parse_product(session: AsyncSession, body: dict[str, Any], existing: Product | None) -> dict[str, Any]:
    """Validates the whole form. Returns column values, or raises 422 with a message per field."""
    fields: dict[str, str] = {}
    everyone = await all_products(session)

    name = _text(body, "name", 160, fields, "Product name")
    if len(name) < 2 and "name" not in fields:
        fields["name"] = "Enter the product name."
    elif any(p.name.lower() == name.lower() and (not existing or p.id != existing.id) for p in everyone):
        fields["name"] = "Another product already has this name."

    category = body.get("category")
    # Only active categories can be chosen, but a product may stay in a category that was deactivated after it was assigned.
    if not isinstance(category, str) or not (category in await categories_admin.active_keys(session) or (existing and category == existing.category)):
        fields["category"] = "Choose a category."
        category = existing.category if existing else "chicken"
    range_ = body.get("range")
    if range_ not in ("chilled", "frozen", "both"):
        fields["range"] = "Choose Chilled, Frozen or Both."
        range_ = existing.range if existing else "both"

    sku = _text(body, "sku", 40, fields, "SKU").upper()
    if sku and not SKU_RE.match(sku):
        fields["sku"] = "Use capital letters, numbers and dashes only (e.g. CC-CHI-012)."
    elif sku and any((p.sku or "") == sku and (not existing or p.id != existing.id) for p in everyone):
        fields["sku"] = "Another product already uses this SKU."

    price = num(body.get("price"))
    if price is None or price < 0 or price > 1000:
        fields["price"] = "Enter a price between £0 and £1,000."
        price = 0
    price_pence = round(price * 100)

    portion = _text(body, "portion", 80, fields, "Portion information") or (DEFAULT_PORTION if category in CURRY_CATEGORIES else "")
    spice = whole(body.get("spiceLevel"))
    if spice is None or not 0 <= spice < len(SPICE_LABELS):
        fields["spiceLevel"] = "Choose a spice level."
        spice = 0
    status = body.get("status")
    if status not in STATUS_LABELS:
        fields["status"] = "Choose a publication status."
        status = "draft"
    avail = body.get("availability")
    if avail not in ("available", "unavailable"):
        fields["availability"] = "Choose available or unavailable."
        avail = "available"
    active = _bool(body.get("active"))
    if active is None:
        fields["active"] = "Choose whether the product is active."
        active = False
    featured = bool(_bool(body.get("featured")))
    bestseller = bool(_bool(body.get("bestseller")))

    image_raw = body.get("image") or ""
    image = _image(image_raw) if image_raw else ""
    if image is None:
        fields["image"] = "Upload the cover image again."
        image = ""
    gallery_raw = body.get("gallery") if isinstance(body.get("gallery"), list) else []
    gallery = [g for g in (_image(x) for x in gallery_raw) if g]
    if len(gallery) != len(gallery_raw):
        fields["gallery"] = "One of the gallery images couldn't be used. Upload it again."
    if len(gallery) > MAX_GALLERY:
        fields["gallery"] = f"Up to {MAX_GALLERY} gallery images."
    image_alt = _text(body, "imageAlt", 200, fields, "Alt text")

    stock = body.get("stock") if isinstance(body.get("stock"), dict) else {}
    tracked = bool(_bool(stock.get("tracked")))
    qty = whole(stock.get("qty"))
    low_at = whole(stock.get("lowAt"))
    if qty is None or not 0 <= qty <= 100_000:
        fields["stockQty"] = "Enter a quantity from 0 to 100,000."
        qty = 0
    if low_at is None or not 0 <= low_at <= 100_000:
        fields["stockLowAt"] = "Enter a number from 0 to 100,000."
        low_at = 5

    values: dict[str, Any] = {
        "name": name,
        "sku": sku or None,
        "category": category,
        "range": range_,
        "spice_level": spice,
        "status": status,
        "active": active,
        "in_stock": avail == "available",
        "dietary": parse_dietary(body.get("dietary"), fields),
        "featured": featured,
        "bestseller": bestseller,
        "short_description": _text(body, "shortDescription", 400, fields, "Short description"),
        "description": _text(body, "description", 4000, fields, "Full description"),
        "image": image,
        "image_alt": image_alt,
        "gallery": ([image] if image else []) + [g for g in gallery if g != image],
        "ingredients": _text(body, "ingredients", 4000, fields, "Ingredients"),
        "allergens": parse_allergens(body.get("allergens"), fields),
        "may_contain": parse_allergens(body.get("mayContain"), fields, key="mayContain") if "mayContain" in body else list(existing.may_contain or []) if existing else [],
        "allergen_notes": _text(body, "allergenNotes", 1000, fields, "Allergen notes") if "allergenNotes" in body else (existing.allergen_notes if existing else ""),
        "food_info_verified": bool(_bool(body.get("foodInfoVerified"))) if "foodInfoVerified" in body else bool(existing.food_info_verified) if existing else False,
        "servings": _text(body, "servings", 80, fields, "Servings") if "servings" in body else (existing.servings if existing else ""),
        "storage": _text(body, "storage", 2000, fields, "Storage instructions"),
        "preparation": [js_trim(line) for line in _text(body, "reheat", 4000, fields, "Reheating instructions").split("\n") if js_trim(line)],
        "related": _relations(body.get("related"), "related", everyone, existing.id if existing else None, fields),
        "addons": _relations(body.get("addons"), "addons", everyone, existing.id if existing else None, fields),
        "stock_tracked": tracked,
        "stock_qty": qty,
        "low_stock_at": low_at,
    }
    if "maxPerOrder" in body:
        mpo = whole(body.get("maxPerOrder"))
        if mpo is None or not 1 <= mpo <= 100:
            fields["maxPerOrder"] = "Enter a number from 1 to 100."
        else:
            values["max_per_order"] = mpo

    # Keep any extra variants (none today) and only change the first one's price and portion label.
    variants = [dict(v) for v in existing.variants] if existing and existing.variants else [{"id": "single"}]
    variants[0].update({"label": portion, "pricePence": price_pence})
    values["variants"] = variants

    # Publication rules: only complete, verified content may go live.
    if status == "published":
        if price_pence <= 0:
            fields.setdefault("price", "Set a price before publishing.")
        if not image:
            fields.setdefault("image", "Add a cover image before publishing.")
        if not image_alt:
            fields.setdefault("imageAlt", "Required before publication: describe the cover image.")
        if not values["ingredients"]:
            fields.setdefault("ingredients", "Add the verified ingredients before publishing.")
    # Switching the website display on needs ingredients too, even for a draft.
    if values["food_info_verified"] and not values["ingredients"]:
        fields.setdefault("ingredients", "Add the ingredients before showing them on the website.")
    if fields:
        raise invalid_fields(fields)
    return values


def changes(p: Product, values: dict[str, Any]) -> dict[str, Any]:
    """What a save changed, for the audit log (old -> new for the key commercial fields)."""
    out: dict[str, Any] = {}
    old_price = p.variants[0]["pricePence"] if p.variants else 0
    if values["variants"][0]["pricePence"] != old_price:
        out["pricePence"] = {"from": old_price, "to": values["variants"][0]["pricePence"]}
    for key in ("name", "sku", "category", "range", "status", "active", "in_stock", "featured", "bestseller", "stock_tracked", "stock_qty", "food_info_verified"):
        if getattr(p, key) != values[key]:
            out[key] = {"from": getattr(p, key), "to": values[key]}
    edited = [k for k in values if k not in out and k != "variants" and getattr(p, k) != values[k]]
    if edited:
        out["edited"] = edited
    return out


# ------------------------------------------------------------------ deletion


async def delete_product(ctx: Ctx, p: Product, staff_id: int) -> None:
    """Removes the product for good. Past orders keep their own copy of the name, price and image."""
    for other in await all_products(ctx.session):
        if other.id == p.id:
            continue
        if p.id in (other.related or []):
            other.related = [i for i in other.related if i != p.id]
        if p.id in (other.addons or []):
            other.addons = [i for i in other.addons if i != p.id]
    if not await ctx.session.get(DeletedProduct, p.slug):
        ctx.session.add(DeletedProduct(slug=p.slug, name=p.name, deleted_at=ctx.now, deleted_by=staff_id))
    await ctx.session.delete(p)
    await ctx.session.flush()


# ------------------------------------------------------------------ export

CSV_COLUMNS = [
    "ID",
    "SKU",
    "Product",
    "Slug",
    "Category",
    "Range",
    "Price (GBP)",
    "Portion",
    "Spice",
    "Content",
    "State",
    "Availability",
    "On website",
    "Featured",
    "Bestseller",
    "Stock tracked",
    "Stock",
    "Low-stock alert at",
    "Dietary",
    "Allergens",
    "Updated",
]


def _cell(value: Any) -> str:
    s = "" if value is None else str(value)
    # Spreadsheet formula injection: a leading = + - @ (or tab / CR) would run as a formula in Excel.
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def to_csv(rows: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(CSV_COLUMNS)
    for r in rows:
        w.writerow(
            [
                _cell(v)
                for v in [
                    r["id"],
                    r["sku"],
                    r["name"],
                    r["slug"],
                    r["categoryLabel"],
                    r["range"].capitalize(),
                    f"{r['pricePence'] / 100:.2f}",
                    r["portion"],
                    r["spiceLabel"],
                    r["statusLabel"],
                    "Active" if r["active"] else "Deactivated",
                    r["availability"],
                    "Yes" if r["website"]["live"] else f"No ({r['website']['reason']})",
                    "Yes" if r["featured"] else "No",
                    "Yes" if r["bestseller"] else "No",
                    "Yes" if r["stock"]["tracked"] else "No",
                    r["stock"]["qty"] if r["stock"]["tracked"] else "",
                    r["stock"]["lowAt"] if r["stock"]["tracked"] else "",
                    ", ".join(r["dietary"]),
                    ", ".join(r["allergens"]),
                    r["updatedAt"] or r["createdAt"],
                ]
            ]
        )
    return "﻿" + buf.getvalue()  # BOM so Excel opens £ and accents correctly
