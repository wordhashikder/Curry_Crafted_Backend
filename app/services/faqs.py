"""FAQs: questions and answers managed in the dashboard. Only active ones reach the website's FAQ page.

Answers are plain text (line breaks allowed) and are always rendered as text, never as HTML.
"""

from typing import Any

from sqlalchemy import func, or_, select

from app.core.context import Ctx
from app.core.http import ApiError, invalid_fields
from app.models import Faq, Staff
from app.services import audit
from app.utils.coerce import js_trim, whole
from app.utils.dates import iso

PAGE_SIZE = 25


def dto(f: Faq) -> dict[str, Any]:
    return {"id": f.id, "question": f.question, "answer": f.answer, "category": f.category, "order": f.display_order, "active": f.active, "updatedAt": iso(f.updated_at)}


async def public(ctx: Ctx) -> list[dict[str, Any]]:
    rows = (await ctx.session.scalars(select(Faq).where(Faq.active.is_(True)).order_by(Faq.display_order, Faq.id))).all()
    return [{"id": f.id, "question": f.question, "answer": f.answer, "category": f.category} for f in rows]


async def list_admin(ctx: Ctx, q: str, status: str, category: str, page: int) -> dict[str, Any]:
    conds = []
    if q.strip():
        like = f"%{q.strip()[:80].replace('%', r'\%').replace('_', r'\_')}%"
        conds.append(or_(Faq.question.ilike(like), Faq.answer.ilike(like)))
    if status == "published":
        conds.append(Faq.active.is_(True))
    elif status == "hidden":
        conds.append(Faq.active.is_(False))
    if category:
        conds.append(Faq.category == category)
    total = int(await ctx.session.scalar(select(func.count()).select_from(Faq).where(*conds)) or 0)
    rows = (await ctx.session.scalars(select(Faq).where(*conds).order_by(Faq.display_order, Faq.id).limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE))).all()
    cats = (await ctx.session.scalars(select(Faq.category).distinct().order_by(Faq.category))).all()
    by = {a: int(n) for a, n in (await ctx.session.execute(select(Faq.active, func.count()).group_by(Faq.active))).all()}
    return {"faqs": [dto(f) for f in rows], "total": total, "page": page, "pages": max(1, -(-total // PAGE_SIZE)), "categories": list(cats), "counts": {"all": sum(by.values()), "published": by.get(True, 0), "hidden": by.get(False, 0)}}


def _clean(body: dict[str, Any]) -> dict[str, Any]:
    fields: dict[str, str] = {}
    question = js_trim(body["question"])[:300] if isinstance(body.get("question"), str) else ""
    answer = body["answer"].strip()[:4000] if isinstance(body.get("answer"), str) else ""
    category = js_trim(body["category"])[:60] if isinstance(body.get("category"), str) else ""
    if len(question) < 5:
        fields["question"] = "Write the question (at least 5 characters)."
    if len(answer) < 5:
        fields["answer"] = "Write the answer (at least 5 characters)."
    active = body.get("active", True)
    if not isinstance(active, bool):
        fields["active"] = "Choose published or hidden."
    order = body.get("order")
    if order not in (None, ""):
        order = whole(order) if not isinstance(order, bool) else None
        if order is None or not 0 <= order <= 100_000:
            fields["order"] = "Display order must be a whole number from 0 to 100,000."
    if fields:
        raise invalid_fields(fields)
    return {"question": question, "answer": answer, "category": category or "General", "active": active, "order": order}


async def create(ctx: Ctx, staff: Staff, body: dict[str, Any]) -> dict[str, Any]:
    c = _clean(body)
    order = c["order"] if isinstance(c["order"], int) else int(await ctx.session.scalar(select(func.coalesce(func.max(Faq.display_order), 0))) or 0) + 1
    f = Faq(question=c["question"], answer=c["answer"], category=c["category"], display_order=order, active=c["active"], created_at=ctx.now, updated_at=ctx.now)
    ctx.session.add(f)
    await ctx.session.flush()
    audit.record(ctx, staff.id, "faq.create", f"FAQ {f.id}", {"question": f.question})
    return dto(f)


async def _get(ctx: Ctx, faq_id: int) -> Faq:
    f = await ctx.session.scalar(select(Faq).where(Faq.id == faq_id).with_for_update())
    if not f:
        raise ApiError("That FAQ no longer exists.", 404)
    return f


async def update(ctx: Ctx, staff: Staff, faq_id: int, body: dict[str, Any]) -> dict[str, Any]:
    f = await _get(ctx, faq_id)
    c = _clean(body)
    f.question, f.answer, f.category, f.active = c["question"], c["answer"], c["category"], c["active"]
    if isinstance(c["order"], int):
        f.display_order = c["order"]
    f.updated_at = ctx.now
    audit.record(ctx, staff.id, "faq.update", f"FAQ {f.id}", {"question": f.question, "active": f.active})
    return dto(f)


async def set_active(ctx: Ctx, staff: Staff, faq_id: int, active: Any) -> dict[str, Any]:
    if not isinstance(active, bool):
        raise ApiError("Invalid value.", 422)
    f = await _get(ctx, faq_id)
    if f.active != active:
        f.active, f.updated_at = active, ctx.now
        audit.record(ctx, staff.id, "faq.publish" if active else "faq.hide", f"FAQ {f.id}")
    return dto(f)


async def move(ctx: Ctx, staff: Staff, faq_id: int, direction: Any) -> dict[str, Any]:
    """Swaps display order with the neighbouring question (up = earlier on the page)."""
    if direction not in ("up", "down"):
        raise ApiError("Invalid value.", 422)
    f = await _get(ctx, faq_id)
    stmt = select(Faq).where(Faq.id != f.id)
    stmt = (
        stmt.where((Faq.display_order < f.display_order) | ((Faq.display_order == f.display_order) & (Faq.id < f.id))).order_by(Faq.display_order.desc(), Faq.id.desc())
        if direction == "up"
        else stmt.where((Faq.display_order > f.display_order) | ((Faq.display_order == f.display_order) & (Faq.id > f.id))).order_by(Faq.display_order, Faq.id)
    )
    other = await ctx.session.scalar(stmt.limit(1).with_for_update())
    if other:
        if other.display_order == f.display_order:  # equal orders: separate them first so the swap is visible
            f.display_order += 1 if direction == "down" else -1
            f.display_order = max(0, f.display_order)
        else:
            f.display_order, other.display_order = other.display_order, f.display_order
        f.updated_at = other.updated_at = ctx.now
        audit.record(ctx, staff.id, "faq.move", f"FAQ {f.id}", {"direction": direction})
    return dto(f)


async def delete(ctx: Ctx, staff: Staff, faq_id: int) -> None:
    f = await _get(ctx, faq_id)
    audit.record(ctx, staff.id, "faq.delete", f"FAQ {f.id}", {"question": f.question})
    await ctx.session.delete(f)
