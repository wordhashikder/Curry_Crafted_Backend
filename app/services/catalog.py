"""Catalogue reads, search and postcode eligibility."""

import re
from typing import Any

from sqlalchemy import select

from app.core.context import Ctx
from app.models import Bundle, ChilledPostcode, FrozenRestriction, Product
from app.utils.dates import iso

DESSERT_CATEGORY = "desserts"
DRINK_CATEGORY = "drinks"
MAIN_CATEGORIES = ["chicken", "lamb", "vegetarian"]


def product_dto(p: Product) -> dict[str, Any]:
    return {
        "id": p.id,
        "slug": p.slug,
        "name": p.name,
        "range": p.range,
        "category": p.category,
        "shortDescription": p.short_description,
        "description": p.description,
        "image": p.image,
        "gallery": p.gallery if p.gallery else [p.image],
        "variants": p.variants,
        "dietary": p.dietary,
        "spiceLevel": p.spice_level,
        "ingredients": p.ingredients,
        "allergens": p.allergens,
        "mayContain": p.may_contain,
        "nutrition": p.nutrition,
        "storage": p.storage,
        "preparation": p.preparation,
        "servings": p.servings,
        "maxPerOrder": p.max_per_order,
        "popularity": p.popularity,
        "featured": p.featured,
        "pricePence": p.variants[0]["pricePence"] if p.variants else 0,
        # Listed products can still be un-purchasable (out of stock).
        "available": bool(p.active and p.in_stock and p.variants),
        "createdAt": iso(p.created_at),
    }


async def all_product_rows(ctx: Ctx) -> list[Product]:
    if "product_rows" not in ctx.cache:
        ctx.cache["product_rows"] = list((await ctx.session.scalars(select(Product).order_by(Product.id))).all())
    return ctx.cache["product_rows"]


async def all_bundle_rows(ctx: Ctx) -> list[Bundle]:
    if "bundle_rows" not in ctx.cache:
        ctx.cache["bundle_rows"] = list((await ctx.session.scalars(select(Bundle).order_by(Bundle.id))).all())
    return ctx.cache["bundle_rows"]


async def get_products(ctx: Ctx) -> list[dict[str, Any]]:
    """Active products for live ranges, most popular first (frozen hidden while the Frozen range is OFF)."""
    if "products" not in ctx.cache:
        rows = [p for p in await all_product_rows(ctx) if p.active and ctx.range_live(p.range)]
        dtos = [product_dto(p) for p in rows]
        dtos.sort(key=lambda p: -p["popularity"])  # stable, like Array.prototype.sort
        ctx.cache["products"] = dtos
    return ctx.cache["products"]


async def get_bundles(ctx: Ctx, products: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    products = products if products is not None else await get_products(ctx)
    rows = sorted([b for b in await all_bundle_rows(ctx) if b.active and ctx.range_live(b.range)], key=lambda b: b.sort_order)
    out = []
    for b in rows:
        eligible = [p for p in products if p["range"] == b.range and p["available"] and p["category"] not in (DESSERT_CATEGORY, DRINK_CATEGORY)]
        max_main = max([0] + [p["pricePence"] for p in eligible if p["category"] in MAIN_CATEGORIES])
        max_side = max([0] + [p["pricePence"] for p in eligible if p["category"] not in MAIN_CATEGORIES])
        max_value = max_main * b.mains_count + max_side * b.sides_count
        out.append(
            {
                "id": b.id,
                "slug": b.slug,
                "name": b.name,
                "description": b.description,
                "image": b.image,
                "range": b.range,
                "serves": b.serves,
                "mainsCount": b.mains_count,
                "sidesCount": b.sides_count,
                "pricePence": b.price_pence,
                # Largest possible saving versus buying the same items individually at today's prices.
                "saveUpToPence": max(0, max_value - b.price_pence),
            }
        )
    return out


def search_products(products: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    terms = [t for t in re.split(r"\s+", query.lower()) if t]
    if not terms:
        return []
    scored = []
    for p in products:
        name = p["name"].lower()
        hay = " ".join([name, p["category"], p["range"], p["shortDescription"], p["description"], " ".join(p["dietary"]), p["ingredients"]]).lower()
        if not all(t in hay for t in terms):
            continue
        score = sum(6 if name.startswith(t) else 4 if t in name else 2 if (t in p["category"] or t in p["range"]) else 1 for t in terms)
        scored.append((score, p))
    scored.sort(key=lambda x: (-x[0], -x[1]["popularity"]))
    return [p for _, p in scored]


# ------------------------------------------------------------------ postcodes

UK_POSTCODE = re.compile(r"^([A-Z]{1,2}[0-9][A-Z0-9]?)([0-9][A-Z]{2})$")


def parse_postcode(raw: Any) -> dict[str, str] | None:
    compact = re.sub(r"[^A-Z0-9]", "", str(raw if raw is not None else "").upper())
    m = UK_POSTCODE.match(compact)
    if not m:
        return None
    outward, inward = m.group(1), m.group(2)
    area = re.match(r"^[A-Z]+", outward).group(0)  # type: ignore[union-attr]
    return {"outward": outward, "inward": inward, "area": area, "formatted": f"{outward} {inward}"}


async def _postcode_rules(ctx: Ctx) -> tuple[list[ChilledPostcode], list[FrozenRestriction]]:
    if "postcode_rules" not in ctx.cache:
        chilled = list((await ctx.session.scalars(select(ChilledPostcode))).all())
        frozen = list((await ctx.session.scalars(select(FrozenRestriction).order_by(FrozenRestriction.id))).all())
        ctx.cache["postcode_rules"] = (chilled, frozen)
    return ctx.cache["postcode_rules"]


async def frozen_restrictions(ctx: Ctx) -> list[dict[str, Any]]:
    _, frozen = await _postcode_rules(ctx)
    rows = sorted(frozen, key=lambda r: r.prefix)
    return [{"prefix": r.prefix, "kind": r.kind, "surchargePence": r.surcharge_pence, "note": r.note, "id": r.id} for r in rows]


async def check_postcode(ctx: Ctx, raw: Any) -> dict[str, Any]:
    """Chilled: only listed outward codes / areas. Frozen: UK-wide unless excluded or surcharged.

    Returns {"valid": False, "error": ...} or {"valid": True, "result": {...}}.
    """
    if not raw or not str(raw).strip():
        return {"valid": False, "error": "Enter a postcode to check delivery."}
    parsed = parse_postcode(raw)
    if not parsed:
        return {"valid": False, "error": "That doesn't look like a full UK postcode. Try something like DY9 8DU."}
    chilled_rules, frozen_rules = await _postcode_rules(ctx)
    chilled = any(r.active and r.prefix.upper() in (parsed["outward"], parsed["area"]) for r in chilled_rules)
    # The most specific rule wins: an outward code beats its postcode area.
    restriction = next((r for r in frozen_rules if r.prefix.upper() == parsed["outward"]), None) or next((r for r in frozen_rules if r.prefix.upper() == parsed["area"]), None)
    if not ctx.frozen_enabled:
        return {
            "valid": True,
            "result": {"postcode": parsed["formatted"], "outward": parsed["outward"], "chilled": chilled, "frozen": False, "frozenSurchargePence": 0, "frozenNote": None},
        }
    kind = restriction.kind if restriction else None
    return {
        "valid": True,
        "result": {
            "postcode": parsed["formatted"],
            "outward": parsed["outward"],
            "chilled": chilled,
            "frozen": kind != "excluded",
            "frozenSurchargePence": restriction.surcharge_pence if kind == "surcharge" and restriction else 0,
            "frozenNote": (restriction.note if restriction else None) or None,
        },
    }
