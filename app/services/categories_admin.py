"""Admin Categories module: the catalogue categories products belong to.

products.category stores a category's `key`. The key is created once and never changes, so renaming or re-ordering a
category can't detach products. A deactivated category stays on the products already in it but is no longer offered
for new ones. A category can only be deleted while no product uses it.
"""

import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import Ctx
from app.core.http import ApiError, invalid_fields
from app.models import Category, Product, Staff
from app.services import audit
from app.utils.coerce import js_trim, whole
from app.utils.dates import iso
from app.utils.slug import slugify

KEY_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


async def product_counts(session: AsyncSession) -> dict[str, tuple[int, int]]:
    """category key -> (all products, products live on the website: active and published)."""
    live = func.count().filter(Product.active.is_(True), Product.status == "published")
    rows = await session.execute(select(Product.category, func.count(), live).group_by(Product.category))
    return {key: (int(total), int(n)) for key, total, n in rows.all()}


def dto(c: Category, counts: dict[str, tuple[int, int]]) -> dict[str, Any]:
    total, live = counts.get(c.key, (0, 0))
    return {
        "id": c.id,
        "key": c.key,
        "name": c.name,
        "description": c.description,
        "displayOrder": c.display_order,
        "active": c.active,
        "products": total,
        "liveProducts": live,
        "updatedAt": iso(c.updated_at or c.created_at),
    }


async def all_rows(session: AsyncSession) -> list[Category]:
    return list((await session.scalars(select(Category).order_by(Category.display_order, Category.id))).all())


async def labels(session: AsyncSession) -> dict[str, str]:
    """key -> display name, for every category (the Products module shows these)."""
    return {c.key: c.name for c in await all_rows(session)}


async def list_all(ctx: Ctx, q: str = "") -> dict[str, Any]:
    counts = await product_counts(ctx.session)
    rows = await all_rows(ctx.session)
    needle = q.strip().lower()[:80]
    shown = [c for c in rows if not needle or needle in f"{c.name} {c.key} {c.description}".lower()]
    return {"categories": [dto(c, counts) for c in shown], "total": len(rows)}


def _parse(body: dict[str, Any], existing: Category | None, others: list[Category]) -> dict[str, Any]:
    fields: dict[str, str] = {}
    name = js_trim(body["name"]) if isinstance(body.get("name"), str) else ""
    if not 2 <= len(name) <= 80:
        fields["name"] = "Enter a category name of 2 to 80 characters."
    elif any(o.name.lower() == name.lower() and (not existing or o.id != existing.id) for o in others):
        fields["name"] = "Another category already has this name."
    description = js_trim(body["description"]) if isinstance(body.get("description"), str) else ""
    if len(description) > 300:
        fields["description"] = "Keep the description to 300 characters."
    order = whole(body.get("displayOrder"))
    if order is None or not 0 <= order <= 999:
        fields["displayOrder"] = "Enter a display order from 0 to 999."
    if fields:
        raise invalid_fields(fields)
    return {"name": name, "description": description, "display_order": order}


async def get(session: AsyncSession, category_id: int, *, lock: bool = False) -> Category:
    stmt = select(Category).where(Category.id == category_id)
    if lock:
        stmt = stmt.with_for_update()
    c = await session.scalar(stmt)
    if not c:
        raise ApiError("That category no longer exists.", 404)
    return c


async def create(ctx: Ctx, staff: Staff, body: dict[str, Any]) -> Category:
    others = await all_rows(ctx.session)
    values = _parse({**body, "displayOrder": body.get("displayOrder", max([c.display_order for c in others] + [0]) + 1)}, None, others)
    base = slugify(values["name"], "category", 40)
    key, n = base, 2
    taken = {c.key for c in others}
    while key in taken:
        key = f"{base[:36]}-{n}"
        n += 1
    c = Category(key=key, active=bool(body.get("active", True)), created_at=ctx.now, **values)
    ctx.session.add(c)
    await ctx.session.flush()
    audit.record(ctx, staff.id, "categories.create", c.key, {"name": c.name})
    return c


async def update(ctx: Ctx, staff: Staff, category_id: int, body: dict[str, Any]) -> Category:
    c = await get(ctx.session, category_id, lock=True)
    values = _parse(body, c, await all_rows(ctx.session))
    diff = {k: {"from": getattr(c, k), "to": v} for k, v in values.items() if getattr(c, k) != v}
    for k, v in values.items():
        setattr(c, k, v)
    c.updated_at = ctx.now
    audit.record(ctx, staff.id, "categories.update", c.key, diff)
    return c


async def set_active(ctx: Ctx, staff: Staff, category_id: int, active: bool) -> Category:
    c = await get(ctx.session, category_id, lock=True)
    if c.active != active:
        c.active = active
        c.updated_at = ctx.now
        audit.record(ctx, staff.id, "categories.activate" if active else "categories.deactivate", c.key, {"name": c.name})
    return c


async def delete(ctx: Ctx, staff: Staff, category_id: int) -> dict[str, Any]:
    c = await get(ctx.session, category_id, lock=True)
    used = int(await ctx.session.scalar(select(func.count()).select_from(Product).where(Product.category == c.key)) or 0)
    if used:
        raise ApiError(f"{c.name} still has {used} product{'s' if used != 1 else ''}. Move them to another category first, or deactivate this one.", 409)
    gone = {"id": c.id, "name": c.name}
    audit.record(ctx, staff.id, "categories.delete", c.key, {"name": c.name})
    await ctx.session.delete(c)
    return gone


async def active_keys(session: AsyncSession) -> set[str]:
    return {c.key for c in await all_rows(session) if c.active}
