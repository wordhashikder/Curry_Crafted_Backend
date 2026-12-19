"""Client content fixes: portion labels, placeholder contact details, lamb wording.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-19 11:00:00

Data only, no schema change. The deploy's seed step only adds missing rows, so corrections to the seed file never reach a
database that already exists. Every step below changes a value only while it still holds the exact old text, so anything
the team has since edited in the admin dashboard is left alone, and running it twice changes nothing.

  1. Products: the active non-curries (starters, rice, naan, sides, desserts, drinks) lose a "Pack · 500g" label. The
     500g pack applies to the individual curries only. Nothing is put in its place (no weight is invented), and the
     "Serves..." text is untouched.
  2. Contact details: the placeholder email and phone become info@currycrafted.co.uk and a demo number
     (replace the number in Admin > Administration > Business Settings before launch).
  3. Meal bundles: "British Lamb" becomes "lamb". The lamb is New Zealand lamb, so no origin is claimed here.
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRY_CATEGORIES = ("chicken", "lamb", "vegetarian")
WRONG_PORTION = "Pack · 500g"
OLD_EMAIL = "hello@currycrafted.example"
NEW_EMAIL = "info@currycrafted.co.uk"
OLD_PHONE = "To be confirmed"
NEW_PHONE = "0121 496 0123"  # Ofcom drama range: never connects to a real line
OLD_LAMB = "British Lamb"
NEW_LAMB = "lamb"


def _as_json(value: object) -> object:
    return json.loads(value) if isinstance(value, str) else value


def upgrade() -> None:
    conn = op.get_bind()

    # 1. Wrong 500g label on active non-curries.
    products = conn.execute(sa.text("SELECT id, category, variants FROM products WHERE active = true")).fetchall()
    for pid, category, raw in products:
        if category in CURRY_CATEGORIES:
            continue
        variants = _as_json(raw)
        if not isinstance(variants, list) or not variants or not isinstance(variants[0], dict):
            continue
        if variants[0].get("label") != WRONG_PORTION:
            continue
        variants[0] = {**variants[0], "label": ""}
        conn.execute(
            sa.text("UPDATE products SET variants = CAST(:v AS jsonb), updated_at = now() WHERE id = :id"),
            {"v": json.dumps(variants, ensure_ascii=False), "id": pid},
        )

    # 2. Placeholder contact details.
    row = conn.execute(sa.text("SELECT value FROM site_settings WHERE key = 'store_config'")).fetchone()
    if row is not None:
        config = _as_json(row[0])
        contact = config.get("contact") if isinstance(config, dict) else None
        if isinstance(contact, dict):
            changed = False
            if contact.get("email") == OLD_EMAIL:
                contact["email"] = NEW_EMAIL
                changed = True
            if contact.get("phone") == OLD_PHONE:
                contact["phone"] = NEW_PHONE
                changed = True
            if changed:
                conn.execute(
                    sa.text("UPDATE site_settings SET value = CAST(:v AS jsonb), updated_at = now(), updated_by = :by WHERE key = 'store_config'"),
                    {"v": json.dumps(config, ensure_ascii=False), "by": "migration 0014"},
                )

    # 3. Lamb wording in the meal bundles.
    bundles = conn.execute(sa.text("SELECT id, description, config FROM bundles")).fetchall()
    for bid, description, raw in bundles:
        config_text = json.dumps(_as_json(raw), ensure_ascii=False) if raw is not None else None
        new_description = (description or "").replace(OLD_LAMB, NEW_LAMB)
        new_config = config_text.replace(OLD_LAMB, NEW_LAMB) if config_text is not None else None
        if new_description == (description or "") and new_config == config_text:
            continue
        conn.execute(
            sa.text("UPDATE bundles SET description = :d, config = CAST(:c AS jsonb) WHERE id = :id"),
            {"d": new_description, "c": new_config, "id": bid},
        )


def downgrade() -> None:
    # Content corrections are not reversed: the old values were wrong or placeholders.
    pass
