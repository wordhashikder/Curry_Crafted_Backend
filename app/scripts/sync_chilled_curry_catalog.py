"""Synchronise Curry Crafted's 64 matched products with Chilled Curry Company.

Safe and repeatable (idempotent):
  1. Updates backend/app/seed/data/seed.json in place for the 64 matched products.
  2. Updates existing PostgreSQL `products` rows by slug in a single transaction.

Preserves product IDs, slugs, SKUs, ranges (chilled/frozen), categories, active/status
flags, stock-tracking fields, related/addon IDs, images, and all customer/order/bundle
records. Only verified fields published on chilledcurrycompany.co.uk are overwritten
(name, regular selling price, description, heat/spice level, and verified vegetarian
dietary tag). Fields not published per-product on Chilled Curry Company (ingredients,
per-product allergens, nutrition, portion weight) are preserved untouched.

Usage:
    uv run python -m app.scripts.sync_chilled_curry_catalog
    uv run python -m app.scripts.sync_chilled_curry_catalog --seed-only
    uv run python -m app.scripts.sync_chilled_curry_catalog --db-only
"""

from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.core.database import dispose_engine, session_factory
from app.models import Product
from app.utils.dates import utcnow

SEED_FILE = Path(__file__).resolve().parent.parent / "seed" / "data" / "seed.json"

# Heat level mapping from Chilled Curry Company `heat_level` -> Curry Crafted `spiceLevel` (0-3, shown as 1-4 chillies):
#   None / "mild"   -> 0 ("Mild")
#   "medium"        -> 1 ("Medium")
#   "slightly_hot"  -> 2 ("Hot" — displayed as SPICY on Chilled Curry)
#   "hot"           -> 2 ("Hot")
# Nothing is mapped to 3 ("Extra Hot"): the client chooses those dishes, so the Products module sets them by hand.
HEAT_TO_SPICE: dict[str | None, int] = {
    None: 0,
    "mild": 0,
    "medium": 1,
    "slightly_hot": 2,
    "hot": 2,
}


@dataclass(frozen=True)
class SourceProduct:
    """Verified product data from chilledcurrycompany.co.uk (live catalog)."""

    name: str
    price_pence: int
    description: str
    heat_level: str | None
    protein_type: str  # "chicken" | "lamb" | "veg"

    @property
    def spice_level(self) -> int:
        return HEAT_TO_SPICE[self.heat_level]

    @property
    def dietary(self) -> list[str]:
        # Chilled Curry Company only publishes vegetarian/meat classification (no vegan or gluten-free tags).
        return ["vegetarian"] if self.protein_type == "veg" else []


# Keyed by Curry Crafted product slug (64 matched products = 45 exact names + 19 naming corrections).
MATCHED_CATALOG: dict[str, SourceProduct] = {
    # --- 45 exact name matches ---
    "apple-crumble": SourceProduct(
        name="Apple Crumble",
        price_pence=350,
        description="Sweet apples and warming spices baked under a golden, buttery crumble, a comforting end to any meal.",
        heat_level=None,
        protein_type="veg",
    ),
    "appletiser": SourceProduct(
        name="Appletiser",
        price_pence=200,
        description="Crisp and sparkling, this apple-infused drink delivers a refreshing burst of fruity sweetness.",
        heat_level=None,
        protein_type="veg",
    ),
    "balti-chicken": SourceProduct(
        name="Balti Chicken",
        price_pence=499,
        description="Succulent chicken pieces bathed in a rich, aromatic Balti sauce, a vibrant and deeply satisfying curry.",
        heat_level="medium",
        protein_type="chicken",
    ),
    "balti-chicken-tikka": SourceProduct(
        name="Balti Chicken Tikka",
        price_pence=549,
        description="Tender chicken tikka simmered in a rich, aromatic Balti sauce, bursting with vibrant spices.",
        heat_level="medium",
        protein_type="chicken",
    ),
    "balti-lamb": SourceProduct(
        name="Balti Lamb",
        price_pence=609,
        description="Tender lamb in a rich, aromatic Balti sauce, slow-cooked to perfection.",
        heat_level="medium",
        protein_type="lamb",
    ),
    "garden-vegetable-curry": SourceProduct(
        name="Balti Vegetables",
        price_pence=499,
        description="A vibrant medley of fresh vegetables simmered in a rich, aromatic Balti sauce. Each bite bursts with flavour and satisfying texture.",
        heat_level="medium",
        protein_type="veg",
    ),
    "bombay-aloo": SourceProduct(
        name="Bombay Aloo",
        price_pence=529,
        description="Tender cubed potatoes simmered in a rich and vibrant onion sauce.",
        heat_level="medium",
        protein_type="veg",
    ),
    "butter-chicken": SourceProduct(
        name="Butter Chicken",
        price_pence=679,
        description="Tender chicken bathed in a rich, creamy tomato and butter sauce, a classic comfort.",
        heat_level="mild",
        protein_type="chicken",
    ),
    "chicken-bhuna": SourceProduct(
        name="Chicken Bhuna",
        price_pence=499,
        description="Tender chicken simmered in a rich, dry curry with aromatic spices, delivering a deep, satisfying flavour.",
        heat_level="medium",
        protein_type="chicken",
    ),
    "chicken-dansak": SourceProduct(
        name="Chicken Dansak",
        price_pence=589,
        description="A vibrant curry with tender chicken, lentils, and a perfect balance of sweet, sour, and spicy flavours.",
        heat_level="slightly_hot",
        protein_type="chicken",
    ),
    "chicken-jalfrezi": SourceProduct(
        name="Chicken Jalfrezi",
        price_pence=549,
        description="Tender chicken pieces and crisp stir-fried onion and peppers unite in a vibrant, spiced tomato and onion sauce.",
        heat_level="slightly_hot",
        protein_type="chicken",
    ),
    "chicken-korma": SourceProduct(
        name="Chicken Korma",
        price_pence=599,
        description="Tender chicken bathed in a rich, creamy, and subtly sweet coconut and almond sauce.",
        heat_level="mild",
        protein_type="chicken",
    ),
    "chicken-madras": SourceProduct(
        name="Chicken Madras",
        price_pence=549,
        description="A fiery South Indian curry with tender chicken slow-cooked in a rich, tangy tomato and spice sauce.",
        heat_level="hot",
        protein_type="chicken",
    ),
    "chicken-pakora": SourceProduct(
        name="Chicken Pakora",
        price_pence=279,
        description="Tender chicken morsels, spiced just right and fried to a golden, crispy perfection.",
        heat_level="mild",
        protein_type="chicken",
    ),
    "chicken-pathia": SourceProduct(
        name="Chicken Pathia",
        price_pence=599,
        description="A delightful dance of sweet, sour, and spicy, our tangy Chicken Pathia features tender chicken in a rich, vibrant sauce.",
        heat_level="slightly_hot",
        protein_type="chicken",
    ),
    "chicken-saag": SourceProduct(
        name="Chicken Saag",
        price_pence=599,
        description="Tender chicken pieces simmered in a vibrant, creamy spinach sauce, rich with aromatic spices.",
        heat_level="medium",
        protein_type="chicken",
    ),
    "chicken-tikka-bhuna": SourceProduct(
        name="Chicken Tikka Bhuna",
        price_pence=579,
        description="Tender Chicken Tikka cooked in an authentically spiced rich tomato and onion sauce.",
        heat_level="medium",
        protein_type="chicken",
    ),
    "chicken-biryani": SourceProduct(
        name="Chicken Tikka Biryani",
        price_pence=699,
        description="Tender Chicken Tikka cooked in rice with onions and spices.",
        heat_level="medium",
        protein_type="chicken",
    ),
    "chicken-tikka-jalfrezi": SourceProduct(
        name="Chicken Tikka Jalfrezi",
        price_pence=599,
        description="Tender chicken tikka pieces and crisp stir-fried onion and peppers unite in a vibrant, spiced tomato and onion sauce.",
        heat_level="slightly_hot",
        protein_type="chicken",
    ),
    "chicken-tikka-korma": SourceProduct(
        name="Chicken Tikka Korma",
        price_pence=649,
        description="Tender Chicken Tikka cooked in a rich, sweet and creamy coconut, almond and onion sauce.",
        heat_level="mild",
        protein_type="chicken",
    ),
    "chicken-tikka-madras": SourceProduct(
        name="Chicken Tikka Madras",
        price_pence=599,
        description="Fiery Madras curry with tender chicken tikka pieces in a hot, tangy sauce.",
        heat_level="hot",
        protein_type="chicken",
    ),
    "chicken-tikka-masala": SourceProduct(
        name="Chicken Tikka Masala",
        price_pence=649,
        description="Tender chicken chunks in a rich, creamy tomato and cashew curry, bursting with aromatic spices.",
        heat_level="mild",
        protein_type="chicken",
    ),
    "chicken-tikka-pathia": SourceProduct(
        name="Chicken Tikka Pathia",
        price_pence=599,
        description="A delightful dance of sweet, sour, and spicy, our tangy Chicken Tikka Pathia features tender chicken tikka in a rich, vibrant sauce.",
        heat_level="hot",
        protein_type="chicken",
    ),
    "chocolate-fudge-cake": SourceProduct(
        name="Chocolate Fudge Cake",
        price_pence=350,
        description="Rich, dense chocolate fudge cake: an intensely satisfying and decadent end to any meal.",
        heat_level=None,
        protein_type="veg",
    ),
    "chocolate-ice-cream": SourceProduct(
        name="Chocolate Ice Cream",
        price_pence=250,
        description="Rich and creamy chocolate ice cream, a decadent end to any feast.",
        heat_level=None,
        protein_type="veg",
    ),
    "cookie-dough": SourceProduct(
        name="Cookie Dough",
        price_pence=350,
        description="A rich, satisfying scoop of sweet cookie dough, studded with playful chocolate chips. So creamy, it practically melts in your mouth with every spoonful.",
        heat_level=None,
        protein_type="veg",
    ),
    "egg-fried-rice": SourceProduct(
        name="Egg Fried Rice",
        price_pence=219,
        description="Fluffy basmati rice stir-fried with golden scrambled eggs and a hint of savoury spice.",
        heat_level=None,
        protein_type="veg",
    ),
    "garlic-fried-rice": SourceProduct(
        name="Garlic Fried Rice",
        price_pence=219,
        description="Fluffy basmati rice stir-fried with fragrant garlic, a delicious aromatic side.",
        heat_level=None,
        protein_type="veg",
    ),
    "kahari-chicken-tikka": SourceProduct(
        name="Kahari Chicken Tikka",
        price_pence=599,
        description="Chargrilled Chicken Tikka cooked in a rich pepper and onion sauce.",
        heat_level="medium",
        protein_type="chicken",
    ),
    "lamb-bhuna": SourceProduct(
        name="Lamb Bhuna",
        price_pence=619,
        description="Succulent lamb pieces, slow-cooked in a rich, aromatic bhuna sauce until fall-apart tender. A deeply spiced curry with a thick, satisfying texture.",
        heat_level="medium",
        protein_type="lamb",
    ),
    "lamb-jalfrezi": SourceProduct(
        name="Lamb Jalfrezi",
        price_pence=649,
        description="Spiced tender lamb cooked in a hot onion sauce with onions and peppers.",
        heat_level="slightly_hot",
        protein_type="lamb",
    ),
    "lamb-madras": SourceProduct(
        name="Lamb Madras",
        price_pence=649,
        description="A fiery classic, our Lamb Madras slow-cooks tender lamb in a rich, aromatic and spicy tomato-based sauce, leaving a satisfying warmth with every bite.",
        heat_level="hot",
        protein_type="lamb",
    ),
    "lamb-pathia": SourceProduct(
        name="Lamb Pathia",
        price_pence=699,
        description="A tantalising balance of sweet, sour, and spicy, this slow-cooked lamb curry offers tender meat in a rich, tangy sauce.",
        heat_level="slightly_hot",
        protein_type="lamb",
    ),
    "lamb-saag": SourceProduct(
        name="Lamb Saag",
        price_pence=699,
        description="Tender lamb pieces simmered in a rich, vibrant spinach and spice curry.",
        heat_level="medium",
        protein_type="lamb",
    ),
    "mint-raita": SourceProduct(
        name="Mint Sauce",
        price_pence=259,
        description="Cool and creamy, our mint sauce offers a refreshing counterpoint with a burst of fresh, sweet mint yogurt.",
        heat_level="mild",
        protein_type="veg",
    ),
    "naga-chicken-tikka": SourceProduct(
        name="Naga Chicken Tikka",
        price_pence=669,
        description="Succulent chicken tikka simmered in a rich, hot chilli pepper and onion sauce.",
        heat_level="hot",
        protein_type="chicken",
    ),
    "north-indian-garlic-chilli-chicken-tikka": SourceProduct(
        name="North Indian Garlic Chilli Chicken Tikka",
        price_pence=649,
        description="Chicken Tikka simmered in a rich garlic, chilli and onion sauce.",
        heat_level="hot",
        protein_type="chicken",
    ),
    "north-indian-garlic-chilli-lamb": SourceProduct(
        name="North Indian Garlic Chilli Lamb",
        price_pence=699,
        description="Tender spiced lamb cooked in a rich garlic, chilli and onion sauce.",
        heat_level="hot",
        protein_type="lamb",
    ),
    "butter-naan": SourceProduct(
        name="Plain Naan",
        price_pence=179,
        description="Our freshly baked naan is soft, fluffy, and perfect for soaking up every last drop of your curry.",
        heat_level=None,
        protein_type="veg",
    ),
    "quorn-masala": SourceProduct(
        name="Quorn Masala",
        price_pence=539,
        description="Creamy masala curry with Quorn pieces in a mild, aromatic sauce.",
        heat_level="mild",
        protein_type="veg",
    ),
    "sticky-toffee-pudding": SourceProduct(
        name="Sticky Toffee Pudding",
        price_pence=350,
        description="Our twist on a classic, this warm and gooey date sponge is drenched in a rich, buttery toffee sauce. A truly indulgent end to any meal.",
        heat_level=None,
        protein_type="veg",
    ),
    "sweet-chilli-sauce": SourceProduct(
        name="Sweet Chilli Sauce",
        price_pence=259,
        description="Sweet, sticky chilli dipping sauce, perfect with our starters.",
        heat_level="hot",
        protein_type="veg",
    ),
    "vanilla-ice-cream": SourceProduct(
        name="Vanilla Ice Cream",
        price_pence=250,
        description="Rich, creamy vanilla ice cream – a cool, sweet finish to your meal.",
        heat_level=None,
        protein_type="veg",
    ),
    "vegetable-jalfrezi": SourceProduct(
        name="Vegetable Jalfrezi",
        price_pence=519,
        description="Mixed vegetables simmered in a hot onion sauce with onions and peppers.",
        heat_level="slightly_hot",
        protein_type="veg",
    ),
    "water": SourceProduct(
        name="Water",
        price_pence=110,
        description="Crisp and revitalising, the perfect palate cleanser.",
        heat_level=None,
        protein_type="veg",
    ),
    # --- 19 naming/spelling corrections ---
    "onion-bhajis": SourceProduct(
        name="Onion Bhaji",
        price_pence=169,
        description="Crispy, golden-fried onion fritters with a mild, savoury spice and a satisfying crunch.",
        heat_level="mild",
        protein_type="veg",
    ),
    "saag-bhaji-fritters": SourceProduct(
        name="Saag Bhajee Fritters",
        price_pence=179,
        description="Sliced onion, spinach, herbs and chilli in a lightly spiced batter.",
        heat_level="medium",
        protein_type="veg",
    ),
    "seekh-kabab": SourceProduct(
        name="Sheek Kebabs",
        price_pence=279,
        description="Skewered and seasoned minced chicken.",
        heat_level="medium",
        protein_type="chicken",
    ),
    "matar-paneer": SourceProduct(
        name="Mattar Paneer",
        price_pence=569,
        description="Toasted paneer cubes and garden peas simmered in a rich onion sauce.",
        heat_level="medium",
        protein_type="veg",
    ),
    "saag-paneer": SourceProduct(
        name="Paneer Saag",
        price_pence=569,
        description="Slightly toasted paneer cubes and spinach cooked in a rich onion sauce.",
        heat_level="medium",
        protein_type="veg",
    ),
    "saag-bhaji-curry": SourceProduct(
        name="Saag Bhajee Curry",
        price_pence=529,
        description="Spinach tossed with fried garlic and then simmered in a rich onion sauce.",
        heat_level="medium",
        protein_type="veg",
    ),
    "tarka-dal": SourceProduct(
        name="Tarka Daal",
        price_pence=529,
        description="Split red lentils tempered with fried garlic.",
        heat_level="medium",
        protein_type="veg",
    ),
    "garlic-naan": SourceProduct(
        name="Garlic Naan",
        price_pence=199,
        description="Soft, fluffy naan infused with garlic and brushed with butter – the perfect aromatic accompaniment.",
        heat_level=None,
        protein_type="veg",
    ),
    "qeema-naan": SourceProduct(
        name="Keema Naan",
        price_pence=279,
        description="Our soft, pillowy naan bread is baked with a delicious, spiced minced lamb filling.",
        heat_level=None,
        protein_type="lamb",
    ),
    "mushroom-pulao-rice": SourceProduct(
        name="Mushroom Pilau Rice",
        price_pence=219,
        description="Fluffy basmati rice studded with earthy mushrooms, a classic and fragrant side.",
        heat_level=None,
        protein_type="veg",
    ),
    "peshawari-naan": SourceProduct(
        name="Peshwari Naan",
        price_pence=249,
        description="Soft, sweet naan stuffed with a delightful mix of coconut, almonds, and raisins.",
        heat_level=None,
        protein_type="veg",
    ),
    "jeera-basmati-rice": SourceProduct(
        name="Pilau Rice",
        price_pence=169,
        description="Fragrant basmati rice, perfectly steamed with aromatic spices for a subtly sweet and savoury experience.",
        heat_level=None,
        protein_type="veg",
    ),
    "basmati-rice": SourceProduct(
        name="Plain Boiled Rice",
        price_pence=139,
        description="Fluffy, perfectly steamed rice, the ideal canvas to soak up your favourite curries.",
        heat_level=None,
        protein_type="veg",
    ),
    "popadoms": SourceProduct(
        name="Poppadoms",
        price_pence=200,
        description="Four crispy, seasoned lentil crisps, perfect for scooping up our delicious curries or enjoying on their own.",
        heat_level="mild",
        protein_type="veg",
    ),
    "brownie": SourceProduct(
        name="Brownies",
        price_pence=350,
        description="Rich, fudgy brownies with a hint of warm Indian spices.",
        heat_level=None,
        protein_type="veg",
    ),
    "cola-barr": SourceProduct(
        name="Barr Cola",
        price_pence=69,
        description="A refreshingly sweet and bubbly cola experience, perfect for quenching your thirst.",
        heat_level=None,
        protein_type="veg",
    ),
    "apple-and-mango": SourceProduct(
        name="J2O Apple & Mango",
        price_pence=180,
        description="A luscious blend of sweet apple and tropical mango, offering a wonderfully fruity and refreshing escape.",
        heat_level=None,
        protein_type="veg",
    ),
    "apple-and-raspberry": SourceProduct(
        name="J2O Apple & Raspberry",
        price_pence=180,
        description="A sparkling burst of sweet apple and tangy raspberry, perfectly quenching and refreshing.",
        heat_level=None,
        protein_type="veg",
    ),
    "sparkling-mango": SourceProduct(
        name="Rubicon Mango",
        price_pence=79,
        description="Escape to the tropics with the sweet, velvety taste of ripe mango in every sip.",
        heat_level=None,
        protein_type="veg",
    ),
}


def sync_seed_file(seed_path: Path = SEED_FILE) -> dict[str, int]:
    """Update matched products inside seed.json while leaving unmatched records untouched."""
    data = json.loads(seed_path.read_text(encoding="utf-8"))
    counts = {
        "reviewed": len(data["products"]),
        "matched": 0,
        "names": 0,
        "prices": 0,
        "descriptions": 0,
        "spice_levels": 0,
        "dietary": 0,
        "products_changed": 0,
    }

    for item in data["products"]:
        src = MATCHED_CATALOG.get(item["slug"])
        if src is None:
            continue
        counts["matched"] += 1
        changed = False

        if item["name"] != src.name:
            item["name"] = src.name
            counts["names"] += 1
            changed = True

        if item["variants"] and item["variants"][0].get("pricePence") != src.price_pence:
            item["variants"][0]["pricePence"] = src.price_pence
            counts["prices"] += 1
            changed = True

        if item["shortDescription"] != src.description or item["description"] != src.description:
            item["shortDescription"] = src.description
            item["description"] = src.description
            counts["descriptions"] += 1
            changed = True

        if item["spiceLevel"] != src.spice_level:
            item["spiceLevel"] = src.spice_level
            counts["spice_levels"] += 1
            changed = True

        if item["dietary"] != src.dietary:
            item["dietary"] = list(src.dietary)
            counts["dietary"] += 1
            changed = True

        if changed:
            counts["products_changed"] += 1

    seed_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return counts


async def sync_database() -> dict[str, int]:
    """Update existing PostgreSQL product rows by slug without touching IDs, SKUs, stock, or relations."""
    counts = {
        "reviewed": 0,
        "matched": 0,
        "names": 0,
        "prices": 0,
        "descriptions": 0,
        "spice_levels": 0,
        "dietary": 0,
        "image_alts": 0,
        "products_changed": 0,
    }
    now = utcnow()
    async with session_factory()() as session:
        rows = list((await session.scalars(select(Product).order_by(Product.id))).all())
        counts["reviewed"] = len(rows)

        for row in rows:
            src = MATCHED_CATALOG.get(row.slug)
            if src is None:
                continue
            counts["matched"] += 1
            changed = False
            old_name = row.name

            if row.name != src.name:
                row.name = src.name
                counts["names"] += 1
                changed = True
                if not row.image_alt or row.image_alt == old_name:
                    row.image_alt = src.name
                    counts["image_alts"] += 1

            variants: list[dict[str, Any]] = [dict(v) for v in (row.variants or [])]
            if variants and variants[0].get("pricePence") != src.price_pence:
                variants[0]["pricePence"] = src.price_pence
                row.variants = variants
                counts["prices"] += 1
                changed = True

            if row.short_description != src.description or row.description != src.description:
                row.short_description = src.description
                row.description = src.description
                counts["descriptions"] += 1
                changed = True

            if row.spice_level != src.spice_level:
                row.spice_level = src.spice_level
                counts["spice_levels"] += 1
                changed = True

            if list(row.dietary or []) != src.dietary:
                row.dietary = list(src.dietary)
                counts["dietary"] += 1
                changed = True

            if changed:
                row.updated_at = now
                counts["products_changed"] += 1

        await session.commit()
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync Curry Crafted catalog with Chilled Curry Company.")
    parser.add_argument("--seed-only", action="store_true", help="Only update seed.json.")
    parser.add_argument("--db-only", action="store_true", help="Only update PostgreSQL.")
    args = parser.parse_args()

    if not args.db_only:
        seed_res = sync_seed_file()
        print("seed.json sync:", json.dumps(seed_res))

    if not args.seed_only:

        async def run_db() -> dict[str, int]:
            try:
                return await sync_database()
            finally:
                await dispose_engine()

        db_res = asyncio.run(run_db())
        print("database sync:", json.dumps(db_res))


if __name__ == "__main__":
    main()
