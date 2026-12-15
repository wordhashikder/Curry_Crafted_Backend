"""Admin Group Orders module (read-only): shared baskets customers started with friends, family or colleagues.

Only what is stored is shown: who owns the group, how many people joined, what has been added, and what that adds up to at
today's menu prices. There is no group payment or group fulfilment yet, so there is no paid/unpaid or delivery status.
"""

from collections import defaultdict
from typing import Any

from sqlalchemy import func, or_, select

from app.core.context import Ctx
from app.models import Customer, GroupOrder, GroupOrderLine, GroupOrderMember, Product
from app.services.csvutil import pounds, to_csv
from app.utils.dates import iso

PAGE_SIZE = 20
STATUSES = ("open", "completed")


def reference(g: GroupOrder) -> str:
    return f"GO-{g.id:04d}"


def _filtered(q: str, status: str):
    stmt = select(GroupOrder, Customer).join(Customer, Customer.id == GroupOrder.owner_id)
    if status in STATUSES:
        stmt = stmt.where(GroupOrder.status == status)
    needle = q.strip()[:80]
    if needle:
        like = f"%{needle.replace('%', r'\%').replace('_', r'\_')}%"
        conds = [GroupOrder.name.ilike(like), GroupOrder.code.ilike(like), Customer.name.ilike(like), Customer.email.ilike(like)]
        digits = needle.upper().removeprefix("GO-").lstrip("0")
        if digits.isdigit() and len(digits) <= 9:
            conds.append(GroupOrder.id == int(digits))
        stmt = stmt.where(or_(*conds))
    return stmt


async def _totals(ctx: Ctx, ids: list[int]) -> dict[int, tuple[int, int]]:
    """group id -> (items, value in pence at current prices). A dish removed from the menu counts for nothing."""
    if not ids:
        return {}
    prices = {p.slug: int(p.variants[0].get("pricePence", 0)) if p.variants else 0 for p in (await ctx.session.scalars(select(Product))).all()}
    out: dict[int, list[int]] = defaultdict(lambda: [0, 0])
    for gid, slug, qty in (
        await ctx.session.execute(select(GroupOrderLine.group_id, GroupOrderLine.product_slug, GroupOrderLine.qty).where(GroupOrderLine.group_id.in_(ids)))
    ).all():
        out[gid][0] += qty
        out[gid][1] += qty * prices.get(slug, 0)
    return {k: (v[0], v[1]) for k, v in out.items()}


def dto(g: GroupOrder, owner: Customer, totals: dict[int, tuple[int, int]]) -> dict[str, Any]:
    items, value = totals.get(g.id, (0, 0))
    return {
        "id": g.id,
        "reference": reference(g),
        "name": g.name,
        "code": g.code,
        "owner": {"id": owner.id, "name": owner.name, "email": owner.email},
        "members": g.member_count,
        "items": items,
        "valuePence": value,
        "status": g.status,
        "statusLabel": "Open" if g.status == "open" else "Completed",
        "openedAt": iso(g.opened_at),
    }


async def list_page(ctx: Ctx, q: str, status: str, page: int) -> dict[str, Any]:
    stmt = _filtered(q, status)
    total = int(await ctx.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    rows = (await ctx.session.execute(stmt.order_by(GroupOrder.opened_at.desc(), GroupOrder.id.desc()).limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE))).all()
    totals = await _totals(ctx, [g.id for g, _ in rows])
    counts = dict((await ctx.session.execute(select(GroupOrder.status, func.count()).group_by(GroupOrder.status))).all())
    return {
        "groups": [dto(g, c, totals) for g, c in rows],
        "total": total,
        "page": page,
        "pages": max(1, -(-total // PAGE_SIZE)),
        "counts": {s: int(counts.get(s, 0)) for s in STATUSES},
    }


async def detail(ctx: Ctx, group_id: int) -> dict[str, Any] | None:
    row = (await ctx.session.execute(select(GroupOrder, Customer).join(Customer, Customer.id == GroupOrder.owner_id).where(GroupOrder.id == group_id))).first()
    if not row:
        return None
    g, owner = row
    totals = await _totals(ctx, [g.id])
    products = {p.slug: p for p in (await ctx.session.scalars(select(Product))).all()}
    lines = (await ctx.session.scalars(select(GroupOrderLine).where(GroupOrderLine.group_id == g.id).order_by(GroupOrderLine.id))).all()
    members = (await ctx.session.scalars(select(GroupOrderMember).where(GroupOrderMember.group_id == g.id).order_by(GroupOrderMember.id))).all()
    return {
        **dto(g, owner, totals),
        "memberList": [{"name": m.name, "items": m.items} for m in members],
        "lines": [
            {
                "name": products[ln.product_slug].name if ln.product_slug in products else ln.product_slug,
                "qty": ln.qty,
                "unitPence": int(products[ln.product_slug].variants[0].get("pricePence", 0)) if ln.product_slug in products and products[ln.product_slug].variants else 0,
            }
            for ln in lines
        ],
    }


async def export_csv(ctx: Ctx, q: str, status: str) -> tuple[str, int]:
    rows = (await ctx.session.execute(_filtered(q, status).order_by(GroupOrder.opened_at.desc(), GroupOrder.id.desc()).limit(5000))).all()
    totals = await _totals(ctx, [g.id for g, _ in rows])
    body = [
        [reference(g), g.name, g.code, c.name, c.email, g.member_count, totals.get(g.id, (0, 0))[0], pounds(totals.get(g.id, (0, 0))[1]), g.status, iso(g.opened_at)]
        for g, c in rows
    ]
    return to_csv(["Reference", "Group", "Code", "Owner", "Owner email", "Members", "Items", "Value at current prices (GBP)", "Status", "Opened"], body), len(rows)
