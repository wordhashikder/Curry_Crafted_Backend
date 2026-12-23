"""Cookie Dough back on the menu: it is one of the five desserts the client asked for.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-21 15:10:00

Data only, no schema change. Migration 0005 (11 December) switched off three "frozen desserts": both ice creams and
Cookie Dough. The ice creams stay hidden at the client's request (0019), but Cookie Dough is one of the five desserts
in the meal bundles and on the menu (Apple Crumble, Brownies, Chocolate Fudge Cake, Cookie Dough, Sticky Toffee
Pudding). Seeding only inserts new rows, so a database that went through 0005 still has it switched off, which made
the menu show 4 desserts and the bundles offer 4 dessert choices.

Only Cookie Dough is touched, only while it is switched off, and running it twice changes nothing.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.get_bind().execute(sa.text("UPDATE products SET active = true, updated_at = now() WHERE slug = 'cookie-dough' AND NOT active"))


def downgrade() -> None:
    """Data fix only: nothing to undo."""
