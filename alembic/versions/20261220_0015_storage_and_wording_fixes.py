"""Remove home-freezing advice and frozen storage text from chilled dishes; description and bundle wording fixes.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-20 12:00:00

Data only, no schema change. The deploy's seed step only adds missing rows, so corrections to the seed file never reach a
database that already exists. Every step changes a value only while it still holds the exact old seeded text, so anything the
team has since edited in the admin dashboard is left alone, and running it twice changes nothing.

  1. Storage: chilled dishes showed "Keep frozen at -18°C..." or "Suitable for home freezing...". Both become one chilled
     wording. The seven artisan desserts (category "desserts") keep their own storage and preparation text: whether they stay
     on the menu is a client decision.
  2. Preparation: the "Cook from frozen." line is removed from the chilled rice, naan and starter items.
  3. Descriptions: capitals, repeated words, one dash style, "steamed" vs "boiled" rice, "yogurt" vs "yoghurt", and leftovers
     ("500g pack", "bake from frozen") on the samosas. Dish names are not changed here.
  4. Meal bundles: "2 rices" becomes "2 rice portions", "Packs Poppadoms" becomes "Packs of Poppadoms", the "Pick Your
     Rices" step becomes "Pick Your Rice", and long dashes become commas.
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DESSERT_CATEGORY = "desserts"

CHILLED_STORAGE = "Keep refrigerated at 0–5°C and use by the date on your pack. Once opened, consume within 24 hours."
DRINK_STORAGE_OLD = "Keep refrigerated at 5°C or below and drink by the use-by date on the bottle. Shake well before serving. Once opened, drink within 24 hours."
DRINK_STORAGE_NEW = "Keep refrigerated at 0–5°C and drink by the use-by date on the bottle. Shake well before serving. Once opened, drink within 24 hours."
STORAGE_REPLACEMENTS: dict[str, str] = {
    "Keep frozen at -18°C or below. Put straight into the freezer when your delivery arrives. If the product has defrosted, keep it refrigerated, use within 24 hours and do not refreeze.": CHILLED_STORAGE,
    "Keep refrigerated at 5°C or below and eat by the use-by date on the pack. Once opened, consume within 24 hours. Suitable for home freezing: freeze on the day of delivery and use within one month. Defrost fully in the fridge before reheating.": CHILLED_STORAGE,
    DRINK_STORAGE_OLD: DRINK_STORAGE_NEW,
}
FROZEN_PREP_LINE = "Cook from frozen."

# (slug, column, old text, new text)
DESCRIPTION_FIXES: list[tuple[str, str, str, str]] = [
    ("chicken-biryani", "short_description", "Tender Chicken Tikka cooked in rice with onions and spices.", "Tender chicken tikka cooked in rice with onions and spices."),
    (
        "chicken-tikka-bhuna",
        "short_description",
        "Tender Chicken Tikka cooked in an authentically spiced rich tomato and onion sauce.",
        "Tender chicken tikka cooked in an authentically spiced, rich tomato and onion sauce.",
    ),
    (
        "chicken-tikka-korma",
        "short_description",
        "Tender Chicken Tikka cooked in a rich, sweet and creamy coconut, almond and onion sauce.",
        "Tender chicken tikka cooked in a rich, sweet and creamy coconut, almond and onion sauce.",
    ),
    (
        "kahari-chicken-tikka",
        "short_description",
        "Chargrilled Chicken Tikka cooked in a rich pepper and onion sauce.",
        "Chargrilled chicken tikka cooked in a rich pepper and onion sauce.",
    ),
    (
        "north-indian-garlic-chilli-chicken-tikka",
        "short_description",
        "Chicken Tikka simmered in a rich garlic, chilli and onion sauce.",
        "Chicken tikka simmered in a rich garlic, chilli and onion sauce.",
    ),
    (
        "lamb-jalfrezi",
        "short_description",
        "Spiced tender lamb cooked in a hot onion sauce with onions and peppers.",
        "Tender spiced lamb cooked in a hot onion sauce with peppers.",
    ),
    (
        "vegetable-jalfrezi",
        "short_description",
        "Mixed vegetables simmered in a hot onion sauce with onions and peppers.",
        "Mixed vegetables simmered in a hot onion sauce with peppers.",
    ),
    (
        "chicken-jalfrezi",
        "short_description",
        "Tender chicken pieces and crisp stir-fried onion and peppers unite in a vibrant, spiced tomato and onion sauce.",
        "Tender chicken pieces and crisp stir-fried onion and peppers unite in a vibrant, spiced tomato sauce.",
    ),
    (
        "chicken-tikka-jalfrezi",
        "short_description",
        "Tender chicken tikka pieces and crisp stir-fried onion and peppers unite in a vibrant, spiced tomato and onion sauce.",
        "Tender chicken tikka pieces and crisp stir-fried onion and peppers unite in a vibrant, spiced tomato sauce.",
    ),
    (
        "garlic-naan",
        "short_description",
        "Soft, fluffy naan infused with garlic and brushed with butter – the perfect aromatic accompaniment.",
        "Soft, fluffy naan infused with garlic and brushed with butter, the perfect aromatic accompaniment.",
    ),
    (
        "vanilla-ice-cream",
        "short_description",
        "Rich, creamy vanilla ice cream – a cool, sweet finish to your meal.",
        "Rich, creamy vanilla ice cream, a cool, sweet finish to your meal.",
    ),
    (
        "chocolate-fudge-cake",
        "short_description",
        "Rich, dense chocolate fudge cake: an intensely satisfying and decadent end to any meal.",
        "Rich, dense chocolate fudge cake, an intensely satisfying and decadent end to any meal.",
    ),
    (
        "basmati-rice",
        "short_description",
        "Fluffy, perfectly steamed rice, the ideal canvas to soak up your favourite curries.",
        "Fluffy, perfectly boiled rice, the ideal canvas to soak up your favourite curries.",
    ),
    (
        "mint-raita",
        "short_description",
        "Cool and creamy, our mint sauce offers a refreshing counterpoint with a burst of fresh, sweet mint yogurt.",
        "Cool and creamy, our mint sauce offers a refreshing counterpoint with a burst of fresh, sweet mint yoghurt.",
    ),
    ("vegetable-samosas", "short_description", "Crisp pastry parcels of spiced potato and pea. 500g pack.", "Crisp pastry parcels of spiced potato and pea."),
    (
        "vegetable-samosas",
        "description",
        "Hand-folded pastry filled with spiced potato, peas and coriander. Bake from frozen until blistered and crisp.",
        "Hand-folded pastry filled with spiced potato, peas and coriander. Bake until blistered and crisp.",
    ),
]
# The description column is a copy of the short text on most dishes; the same fixes apply while it is still identical.
for _slug, _col, _old, _new in list(DESCRIPTION_FIXES):
    if _col == "short_description" and _slug != "vegetable-samosas":
        DESCRIPTION_FIXES.append((_slug, "description", _old, _new))

# Applied to the text of each bundle (description and configuration) in this order.
BUNDLE_REPLACEMENTS: list[tuple[str, str]] = [
    (" — ", ", "),
    ("2 rices", "2 rice portions"),
    ("4 rices", "4 rice portions"),
    ("Pick Your Rices", "Pick Your Rice"),
    ("Packs Poppadoms", "Packs of Poppadoms"),
]


def _as_json(value: object) -> object:
    return json.loads(value) if isinstance(value, str) else value


def upgrade() -> None:
    conn = op.get_bind()

    # 1 + 2. Storage and preparation text on the chilled dishes.
    rows = conn.execute(sa.text("SELECT id, category, storage, preparation FROM products")).fetchall()
    for pid, category, storage, raw_prep in rows:
        new_storage = storage
        new_prep = _as_json(raw_prep)
        if category != DESSERT_CATEGORY:
            new_storage = STORAGE_REPLACEMENTS.get(storage or "", storage)
            if isinstance(new_prep, list):
                new_prep = [line for line in new_prep if line != FROZEN_PREP_LINE]
        if new_storage == storage and new_prep == _as_json(raw_prep):
            continue
        conn.execute(
            sa.text("UPDATE products SET storage = :s, preparation = CAST(:p AS jsonb), updated_at = now() WHERE id = :id"),
            {"s": new_storage, "p": json.dumps(new_prep, ensure_ascii=False), "id": pid},
        )

    # 3. Description wording, only while the text is still the original.
    for slug, column, old, new in DESCRIPTION_FIXES:
        conn.execute(
            sa.text(f"UPDATE products SET {column} = :new, updated_at = now() WHERE slug = :slug AND {column} = :old"),  # noqa: S608 - column names are constants above
            {"new": new, "old": old, "slug": slug},
        )

    # 4. Meal bundle wording.
    bundles = conn.execute(sa.text("SELECT id, description, config FROM bundles")).fetchall()
    for bid, description, raw in bundles:
        config_text = json.dumps(_as_json(raw), ensure_ascii=False) if raw is not None else None
        new_description = description or ""
        new_config = config_text
        for old, new in BUNDLE_REPLACEMENTS:
            new_description = new_description.replace(old, new)
            if new_config is not None:
                new_config = new_config.replace(old, new)
        if new_description == (description or "") and new_config == config_text:
            continue
        conn.execute(
            sa.text("UPDATE bundles SET description = :d, config = CAST(:c AS jsonb) WHERE id = :id"),
            {"d": new_description, "c": new_config, "id": bid},
        )


def downgrade() -> None:
    # Content corrections are not reversed: the old wording was inconsistent or no longer applies.
    pass
