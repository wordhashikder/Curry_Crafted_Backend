"""Seed the database. Safe to run again: it only adds what's missing and never overwrites changes.

    uv run python -m app.seed

- Catalogue, delivery rules and business settings from app/seed/data/seed.json (first run only, per item).
- The first Super Admin, from SEED_SUPERADMIN_EMAIL / SEED_SUPERADMIN_PASSWORD (must change password on first sign-in).
- Catalogue photo paths are pointed at their Cloudinary copies (app/seed/data/cloudinary-images.json, see D8).
- Demo customer data (SEED_DEMO_DATA=true and SEED_DEMO_CUSTOMER_PASSWORD set): the account, orders, points,
  referrals, plans, group orders and notifications the dashboard pages were designed with.
"""

import asyncio
import json
import logging
from datetime import timedelta
from pathlib import Path

from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.database import dispose_engine, session_factory
from app.core.permissions import SUPER_ADMIN
from app.core.security import hash_password
from app.models import Bundle, ChilledPostcode, DeletedProduct, FrozenRestriction, Product, PromoCode, SiteSetting, Staff
from app.seed.demo import seed_demo
from app.services.image_map import apply_map
from app.services.products_admin import assign_missing_skus
from app.services.settings import FROZEN_RANGE_KEY, STORE_CONFIG_KEY
from app.utils.dates import utcnow

log = logging.getLogger("seed")
SEED_FILE = Path(__file__).parent / "data" / "seed.json"


async def seed() -> dict[str, int]:
    settings = get_settings()
    data = json.loads(SEED_FILE.read_text(encoding="utf-8"))
    added: dict[str, int] = {}
    now = utcnow()
    async with session_factory()() as s:
        if not await s.get(SiteSetting, STORE_CONFIG_KEY):
            s.add(SiteSetting(key=STORE_CONFIG_KEY, value=data["config"], updated_by="seed"))
            added["store_config"] = 1
        if not await s.get(SiteSetting, FROZEN_RANGE_KEY):
            s.add(SiteSetting(key=FROZEN_RANGE_KEY, value=False, updated_by="seed"))

        # Products deleted in the admin stay deleted: the seed never brings them back.
        existing = set((await s.scalars(select(Product.slug))).all()) | set((await s.scalars(select(DeletedProduct.slug))).all())
        n = 0
        for p in data["products"]:
            if p["slug"] in existing:
                continue
            s.add(
                Product(
                    slug=p["slug"],
                    name=p["name"],
                    range=p["range"],
                    category=p["category"],
                    short_description=p["shortDescription"],
                    description=p["description"],
                    image=p["image"],
                    gallery=p["gallery"],
                    variants=p["variants"],
                    dietary=p["dietary"],
                    spice_level=p["spiceLevel"],
                    ingredients=p["ingredients"],
                    allergens=p["allergens"],
                    may_contain=p["mayContain"],
                    nutrition=p["nutrition"],
                    storage=p["storage"],
                    preparation=p["preparation"],
                    servings=p["servings"],
                    active=p["active"],
                    in_stock=p["inStock"],
                    max_per_order=p["maxPerOrder"],
                    popularity=p["popularity"],
                    featured=p["featured"],
                    created_at=now - timedelta(days=p["daysAgo"]),
                    image_alt=p["name"],
                    allergen_notes=p.get("allergenNotes", ""),
                )
            )
            n += 1
        added["products"] = n
        if n:
            await s.flush()
            await assign_missing_skus(s)

        existing = set((await s.scalars(select(Bundle.slug))).all())
        new_bundles = [b for b in data["bundles"] if b["slug"] not in existing]
        for b in new_bundles:
            s.add(
                Bundle(
                    slug=b["slug"],
                    name=b["name"],
                    tagline=b.get("tagline", ""),
                    description=b["description"],
                    image=b["image"],
                    range=b["range"],
                    serves=b["serves"],
                    mains_count=b["mainsCount"],
                    sides_count=b["sidesCount"],
                    price_pence=b["pricePence"],
                    original_price_pence=b.get("originalPricePence", 0),
                    config=b.get("config"),
                    sort_order=b["sortOrder"],
                )
            )
        added["bundles"] = len(new_bundles)

        existing = set((await s.scalars(select(ChilledPostcode.prefix))).all())
        for prefix in data["chilledPostcodes"]:
            if prefix not in existing:
                s.add(ChilledPostcode(prefix=prefix, active=True))
        existing = set((await s.scalars(select(FrozenRestriction.prefix))).all())
        for r in data["frozenRestrictions"]:
            if r["prefix"] not in existing:
                s.add(FrozenRestriction(prefix=r["prefix"], kind=r["kind"], surcharge_pence=r["surchargePence"], note=r["note"]))
        existing = set((await s.scalars(select(PromoCode.code))).all())
        for p in data["promoCodes"]:
            if p["code"] not in existing:
                s.add(PromoCode(code=p["code"], kind=p["kind"], value=p["value"], min_spend_pence=p["minSpendPence"], description=p["description"], active=True))
        await s.flush()

        # First Super Admin.
        email = (settings.seed_superadmin_email or "").strip().lower()
        password = settings.seed_superadmin_password.get_secret_value() if settings.seed_superadmin_password else ""
        if email and password:
            if not await s.scalar(select(Staff.id).where(func.lower(Staff.email) == email)):
                s.add(Staff(email=email, name=settings.seed_superadmin_name, role=SUPER_ADMIN, password_hash=hash_password(password), active=True, must_change_password=True))
                added["super_admin"] = 1
        else:
            log.warning("SEED_SUPERADMIN_EMAIL / SEED_SUPERADMIN_PASSWORD not set: no Super Admin created")

        await s.commit()

        if settings.seed_demo_data and settings.seed_demo_customer_password:
            added["demo_customer"] = await seed_demo(s, settings.seed_demo_customer_password.get_secret_value())
            await s.commit()
        # Catalogue photos live on Cloudinary once uploaded (D8): point any local paths at their Cloudinary copies.
        if images := await apply_map(s):
            added["cloudinary_images"] = images
        await s.commit()
    return added


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    async def run() -> dict[str, int]:
        try:
            return await seed()
        finally:
            await dispose_engine()

    log.info("seed complete: %s", asyncio.run(run()))


if __name__ == "__main__":
    main()
