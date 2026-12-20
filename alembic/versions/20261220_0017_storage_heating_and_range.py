"""Storage and heating wording that follows the reference site; take three products out of the approved range.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-20 16:00:00

Data only, no schema change. Client decisions of 20 December 2026:

  1. Storage on chilled dishes becomes "Keep refrigerated at 0–5°C and follow the use-by date."
  2. Curries: microwave 3–4 minutes (stirring halfway) or pan 5–7 minutes, with the food-safety note.
  3. Rice, pakora, bhaji, kebabs, poppadoms and samosas: "Follow the heating instructions on the pack."
     Naan: "Reheat briefly in a dry pan or in the microwave." This also removes the rice line that sat under the naan
     and the samosas, and the oven line that sat under the rice.
  4. Dal Makhani, Mango Lassi and J2O Apple & Passion Fruit are deactivated (outside the approved 64-product range).
     They stay in the admin and can be switched on again from the Products page.

The seven desserts (category "desserts") keep their storage and preparation text. Every step changes a value only while it still
holds the exact text this project seeded, so wording edited in the admin dashboard is left alone, and running it twice changes nothing.
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DESSERT_CATEGORY = "desserts"
CURRY_CATEGORIES = ("chicken", "lamb", "vegetarian")

STORAGE_OLD = "Keep refrigerated at 0–5°C and use by the date on your pack. Once opened, consume within 24 hours."
STORAGE_NEW = "Keep refrigerated at 0–5°C and follow the use-by date."

FOOD_SAFETY_NOTE = "Heat until piping hot throughout (at least 75°C), stirring halfway where applicable. Allow to stand before serving, and do not reheat more than once."
CURRY_PREP_OLD: list[str] = [
    "Important: Always ensure your meal is piping hot throughout before serving, do not reheat more than once.",
    "Microwave: Remove outer lid, pierce film. Heat for 3–5 minutes, stirring halfway, until fully hot.",
    "Oven: Transfer contents to an oven-safe dish, cover. Pre-heated oven 180°C, heat for 12–18 minutes, stir halfway through.",
    "Hob: Pour into a saucepan, heat on medium, stir regularly until piping hot.",
]
CURRY_PREP_NEW: list[str] = [
    f"Important: {FOOD_SAFETY_NOTE}",
    "Microwave: Heat for 3–4 minutes, stirring halfway, until piping hot throughout. Times vary by microwave.",
    "Pan: Heat gently in a pan for 5–7 minutes, stirring, until piping hot throughout.",
]

SIDE_PREP_OLD_A: list[str] = [
    "Microwave (800W): pierce the film and heat for 2 minutes.",
    "Oven (breads and bhajis): place on a baking tray at 180°C fan for 4–6 minutes.",
    "Check the food is piping hot throughout before serving.",
]
SIDE_PREP_OLD_B: list[str] = [
    "Oven: place on a baking tray at 190°C fan for 10–12 minutes until piping hot.",
    "Rice: microwave (800W) in the pierced pouch for 3–4 minutes.",
]
PACK_INSTRUCTIONS: list[str] = ["Follow the heating instructions on the pack."]
NAAN_INSTRUCTIONS: list[str] = ["Reheat briefly in a dry pan or in the microwave."]
NAAN_SLUGS = ("butter-naan", "garlic-naan", "peshawari-naan", "qeema-naan")
PACK_SLUGS = (
    "jeera-basmati-rice",
    "basmati-rice",
    "egg-fried-rice",
    "garlic-fried-rice",
    "mushroom-pulao-rice",
    "chicken-pakora",
    "onion-bhajis",
    "saag-bhaji-fritters",
    "seekh-kabab",
    "vegetable-samosas",
    "popadoms",
)
DEACTIVATE_SLUGS = ("dal-makhani", "mango-lassi", "apple-and-passion-fruit")


def _as_list(value: object) -> object:
    return json.loads(value) if isinstance(value, str) else value


def upgrade() -> None:
    conn = op.get_bind()

    rows = conn.execute(sa.text("SELECT id, slug, category, storage, preparation FROM products")).fetchall()
    for pid, slug, category, storage, raw_prep in rows:
        if category == DESSERT_CATEGORY:
            continue
        prep = _as_list(raw_prep)
        new_storage, new_prep = storage, prep
        if storage == STORAGE_OLD:
            new_storage = STORAGE_NEW
        if category in CURRY_CATEGORIES and prep == CURRY_PREP_OLD:
            new_prep = CURRY_PREP_NEW
        elif slug in NAAN_SLUGS and prep in (SIDE_PREP_OLD_A, SIDE_PREP_OLD_B):
            new_prep = NAAN_INSTRUCTIONS
        elif slug in PACK_SLUGS and prep in (SIDE_PREP_OLD_A, SIDE_PREP_OLD_B):
            new_prep = PACK_INSTRUCTIONS
        if new_storage == storage and new_prep == prep:
            continue
        conn.execute(
            sa.text("UPDATE products SET storage = :s, preparation = CAST(:p AS jsonb), updated_at = now() WHERE id = :id"),
            {"s": new_storage, "p": json.dumps(new_prep, ensure_ascii=False), "id": pid},
        )

    conn.execute(
        sa.text("UPDATE products SET active = false, updated_at = now() WHERE slug = ANY(:slugs) AND active"),
        {"slugs": list(DEACTIVATE_SLUGS)},
    )


def downgrade() -> None:
    # Content corrections are not reversed. Switch the three products back on from the admin Products page if needed.
    pass
