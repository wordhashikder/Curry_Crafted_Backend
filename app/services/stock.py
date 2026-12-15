"""Stock tracking for products that have it switched on in the admin Products module.

Stock is taken when an order is placed, inside the same database transaction that stores the order, with the product
rows locked, so two customers can never buy the last portion twice. Products without tracking are never limited.
"""

from collections import defaultdict
from typing import Any

from sqlalchemy import select

from app.core.context import Ctx
from app.core.http import ApiError
from app.models import Product


def demand_by_product(lines: list[dict[str, Any]]) -> dict[int, int]:
    """Portions needed per product id: direct product lines plus the dishes inside bundles."""
    need: dict[int, int] = defaultdict(int)
    for ln in lines:
        if ln.get("type") == "product" and ln.get("refId"):
            need[ln["refId"]] += ln["qty"]
        for c in ln.get("contents") or []:
            need[c["productId"]] += c["qty"] * ln["qty"]
    return dict(need)


async def take_stock(ctx: Ctx, lines: list[dict[str, Any]]) -> None:
    need = demand_by_product(lines)
    if not need:
        return
    rows = (
        await ctx.session.scalars(
            select(Product)
            .where(Product.id.in_(list(need)), Product.stock_tracked.is_(True))
            .order_by(Product.id)  # same lock order everywhere: no deadlocks
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).all()
    for row in rows:
        if row.stock_qty < need[row.id]:
            left = max(0, row.stock_qty)
            msg = f"Sorry, {row.name} has just sold out." if left == 0 else f"Sorry, only {left} {row.name} left in stock. Please update your basket."
            raise ApiError(msg, 409)
    for row in rows:
        row.stock_qty -= need[row.id]


async def restore_stock(ctx: Ctx, items: list[Any]) -> None:
    """Puts the portions of a cancelled order back (order items: product lines and the dishes inside bundles)."""
    need: dict[int, int] = defaultdict(int)
    for it in items:
        if it.kind == "product" and it.ref_id:
            need[it.ref_id] += it.quantity
        for c in it.contents or []:
            need[c["productId"]] += c["qty"] * it.quantity
    if not need:
        return
    rows = (
        await ctx.session.scalars(
            select(Product).where(Product.id.in_(list(need)), Product.stock_tracked.is_(True)).order_by(Product.id).with_for_update().execution_options(populate_existing=True)
        )
    ).all()
    for row in rows:
        row.stock_qty += need[row.id]
