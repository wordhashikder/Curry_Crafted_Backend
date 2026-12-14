"""Client requirements, 14 Dec: four-level spice scale and the standard reheating instructions.

Data migration for databases that already hold the earlier catalogue (the seed only inserts missing rows).

- Spice levels. The stored value is still the 0-3 index, but the words changed from
  Mild / Gentle Heat / Medium / Hot to Mild / Medium / Hot / Extra Hot (shown as 1-4 chillies):
      old 0 Mild        -> 0 Mild
      old 1 Gentle Heat -> 1 Medium  (provisional: never understate heat; the client confirms these dishes)
      old 2 Medium      -> 1 Medium
      old 3 Hot         -> 2 Hot
  Nothing becomes 3 (Extra Hot) yet; the client chooses those dishes and staff set them in the Products module.
  This remap is a one-off by nature (Alembic records it, so it runs once); it is not value-idempotent.
- Reheating. Individual curries (chicken, lamb, vegetarian) get the client's wording: an "Important" line and
  Microwave / Oven / Hob steps. Only rows that still differ are written, so re-running changes nothing.
  Sides, accompaniments, desserts and drinks keep their own instructions until the client confirms them.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-14 10:30:00
"""

import json
from collections.abc import Sequence
from datetime import UTC, datetime

from alembic import op
from sqlalchemy import text

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRY_CATEGORIES = ["chicken", "lamb", "vegetarian"]
REHEATING = [
    "Important: Always ensure your meal is piping hot throughout before serving, do not reheat more than once.",
    "Microwave: Remove outer lid, pierce film. Heat for 3–5 minutes, stirring halfway, until fully hot.",
    "Oven: Transfer contents to an oven-safe dish, cover. Pre-heated oven 180°C, heat for 12–18 minutes, stir halfway through.",
    "Hob: Pour into a saucepan, heat on medium, stir regularly until piping hot.",
]


def upgrade() -> None:
    bind = op.get_bind()
    now = datetime.now(UTC)

    # 1. Spice scale: one statement, so every row is remapped from its old value exactly once.
    bind.execute(
        text(
            """
            UPDATE products
            SET spice_level = CASE spice_level WHEN 1 THEN 1 WHEN 2 THEN 1 WHEN 3 THEN 2 ELSE spice_level END,
                updated_at = :now
            WHERE spice_level IN (1, 2, 3)
            """
        ),
        {"now": now},
    )

    # 2. Reheating instructions for the individual curries.
    bind.execute(
        text(
            """
            UPDATE products
            SET preparation = CAST(:steps AS jsonb), updated_at = :now
            WHERE category = ANY(:categories)
              AND preparation IS DISTINCT FROM CAST(:steps AS jsonb)
            """
        ),
        {"steps": json.dumps(REHEATING, ensure_ascii=False), "categories": CURRY_CATEGORIES, "now": now},
    )


def downgrade() -> None:
    # Spice words go back to the old scale (Medium -> 2, Hot -> 3, Extra Hot -> 3). The old curry instructions
    # and the old "Gentle Heat" assignments are not restored; they live in the earlier seed and the 0008 data.
    bind = op.get_bind()
    bind.execute(text("UPDATE products SET spice_level = CASE spice_level WHEN 1 THEN 2 WHEN 2 THEN 3 WHEN 3 THEN 3 ELSE spice_level END WHERE spice_level IN (1, 2, 3)"))
