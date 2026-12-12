"""Client review, 12 Dec: bundle wording, curry servings, drinks pack labels, Keema Naan, WELCOME10.

An idempotent data migration for databases that already hold the earlier catalogue. The seed only inserts rows
that are missing, so a change to an existing row has to be made here. Every statement is conditional: it matches
only rows that still differ from the approved value, so on a database that is already correct it changes nothing
(no row is touched and no updated_at moves), and running it twice is the same as running it once.

- Drinks: no pack / volume label and no servings text (they are not sold in 500g packs).
- Individual curries (chicken, lamb, vegetarian): no "Serves 1-2" text. Servings are shown on bundles only.
- Keema Naan (slug qeema-naan): contains minced lamb, so it carries no vegetarian marking.
- Chilled bundles: the curry step reads "Choose Your Curry" / "Choose Your Curries" because lamb is offered too.
- WELCOME10 placeholder promotion: switched off. The row is kept, because past orders reference the code.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-12 10:50:00
"""

import json
from collections.abc import Sequence
from datetime import UTC, datetime

from alembic import op
from sqlalchemy import text

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRY_CATEGORIES = ["chicken", "lamb", "vegetarian"]
CURRY_STEP_TITLES = {
    "Pick Your Chicken Curry": "Choose Your Curry",
    "Pick Your Chicken Curries": "Choose Your Curries",
}
OLD_SOLO_DESCRIPTION = "Pick any 1 chicken curry, 1 rice, 1 naan and 1 artisan dessert — or upgrade to British Lamb for +£1.99"
NEW_SOLO_DESCRIPTION = "Pick any 1 curry, 1 rice, 1 naan and 1 artisan dessert — or upgrade to British Lamb for +£1.99"


def upgrade() -> None:
    bind = op.get_bind()
    now = datetime.now(UTC)

    # 1. Drinks: clear the pack label (first variant) and servings text, only where one is still set.
    bind.execute(
        text(
            """
            UPDATE products
            SET variants = jsonb_set(variants, '{0,label}', '""'::jsonb),
                servings = '',
                updated_at = :now
            WHERE category = 'drinks'
              AND ((jsonb_array_length(variants) > 0 AND COALESCE(variants #>> '{0,label}', '') <> '')
                   OR servings <> '')
            """
        ),
        {"now": now},
    )

    # 2. Individual curries: no per-portion servings text.
    bind.execute(
        text("UPDATE products SET servings = '', updated_at = :now WHERE category = ANY(:cats) AND servings <> ''"),
        {"cats": CURRY_CATEGORIES, "now": now},
    )

    # 3. Keema Naan: not vegetarian.
    bind.execute(
        text("UPDATE products SET dietary = '[]'::jsonb, updated_at = :now WHERE slug = 'qeema-naan' AND dietary <> '[]'::jsonb"),
        {"now": now},
    )

    # 4. Bundles: curry step titles in the configuration, and the Solo Artisan Box description.
    rows = bind.execute(text("SELECT id, description, config FROM bundles WHERE config IS NOT NULL")).fetchall()
    for bundle_id, description, config in rows:
        cfg = json.loads(config) if isinstance(config, str) else config
        changed = False
        for step in (cfg or {}).get("steps", []):
            new_title = CURRY_STEP_TITLES.get(step.get("title"))
            if new_title:
                step["title"] = new_title
                changed = True
        new_description = NEW_SOLO_DESCRIPTION if description == OLD_SOLO_DESCRIPTION else description
        if changed or new_description != description:
            bind.execute(
                text("UPDATE bundles SET config = CAST(:config AS jsonb), description = :description WHERE id = :id"),
                {"config": json.dumps(cfg), "description": new_description, "id": bundle_id},
            )

    # 5. WELCOME10 placeholder promotion off (kept, not deleted).
    bind.execute(text("UPDATE promo_codes SET active = false WHERE code = 'WELCOME10' AND active"))


def downgrade() -> None:
    # Content corrections approved by the client; there is nothing to restore. Only the placeholder promotion is
    # switched back on so the downgrade matches the previous revision's behaviour.
    bind = op.get_bind()
    bind.execute(text("UPDATE promo_codes SET active = true WHERE code = 'WELCOME10'"))
