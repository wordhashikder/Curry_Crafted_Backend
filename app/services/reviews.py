"""Customer reviews: staff moderation and the public feed.

A customer writes one review per paid order (app/services/account_features.py); it starts as "pending".
Staff approve or reject it in the admin Reviews screen. Approved reviews are shown on the website only while the
"homepage reviews" switch is ON. The switch is OFF by default and the public feed returns nothing while it is off,
so hiding the section does not depend on the website alone.
"""

from typing import Any

from sqlalchemy import func, or_, select

from app.core.context import Ctx
from app.core.http import ApiError
from app.models import Customer, Order, OrderReview, SiteSetting, Staff
from app.services import audit
from app.services.settings import write_setting
from app.utils.dates import iso

HOMEPAGE_REVIEWS_KEY = "homepage_reviews_enabled"
STATUSES = ("pending", "approved", "rejected")
PAGE_SIZE = 20
PUBLIC_LIMIT = 12


def display_name(full_name: str) -> str:
    """First name and the initial of the last name ("Sarah Khan" -> "Sarah K."). Reviews never show a full name."""
    parts = full_name.split()
    if not parts:
        return "A customer"
    first = parts[0][:30]
    return f"{first} {parts[-1][0].upper()}." if len(parts) > 1 else first


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def admin_dto(review: OrderReview, customer_name: str, reference: str) -> dict[str, Any]:
    return {
        "id": review.id,
        "rating": review.rating,
        "headline": review.headline,
        "reflections": review.reflections,
        "status": review.status,
        "customerName": customer_name,
        "shownAs": display_name(customer_name),
        "orderReference": reference,
        "createdAt": iso(review.created_at),
        "moderatedAt": iso(review.moderated_at),
        "moderatedBy": review.moderated_by,
    }


async def homepage_state(ctx: Ctx) -> dict[str, Any]:
    row = await ctx.session.get(SiteSetting, HOMEPAGE_REVIEWS_KEY)
    return {"enabled": bool(row and row.value is True), "updatedAt": iso(row.updated_at) if row else None, "updatedBy": row.updated_by if row else None}


async def set_homepage(ctx: Ctx, staff: Staff, enabled: bool) -> dict[str, Any]:
    before = (await homepage_state(ctx))["enabled"]
    await write_setting(ctx.session, HOMEPAGE_REVIEWS_KEY, enabled, staff.name)
    audit.record(ctx, staff.id, "settings.homepage_reviews", HOMEPAGE_REVIEWS_KEY, {"from": before, "to": enabled})
    await ctx.session.commit()
    return await homepage_state(ctx)


async def list_admin(ctx: Ctx, status: str, q: str, page: int) -> dict[str, Any]:
    stmt = select(OrderReview, Customer.name, Order.reference).join(Customer, Customer.id == OrderReview.customer_id).join(Order, Order.id == OrderReview.order_id)
    if status in STATUSES:
        stmt = stmt.where(OrderReview.status == status)
    term = q.strip()[:80]
    if term:
        like = f"%{_escape_like(term)}%"
        stmt = stmt.where(or_(OrderReview.headline.ilike(like, escape="\\"), OrderReview.reflections.ilike(like, escape="\\"), Customer.name.ilike(like, escape="\\"), Order.reference.ilike(like, escape="\\")))
    total = await ctx.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    pages = max(1, -(-total // PAGE_SIZE))
    page = min(max(page, 1), pages)
    rows = (await ctx.session.execute(stmt.order_by(OrderReview.created_at.desc(), OrderReview.id.desc()).limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE))).all()
    counts = {s: 0 for s in STATUSES}
    for s, n in (await ctx.session.execute(select(OrderReview.status, func.count()).group_by(OrderReview.status))).all():
        if s in counts:
            counts[s] = n
    return {
        "reviews": [admin_dto(r, name, ref) for r, name, ref in rows],
        "total": total,
        "page": page,
        "pages": pages,
        "pageSize": PAGE_SIZE,
        "counts": counts,
        "homepage": await homepage_state(ctx),
    }


async def set_status(ctx: Ctx, staff: Staff, review_id: int, status: str) -> dict[str, Any]:
    if status not in STATUSES:
        raise ApiError("Choose approved, rejected or pending.", 422)
    review = await ctx.session.get(OrderReview, review_id)
    if not review:
        raise ApiError("That review no longer exists.", 404)
    before = review.status
    if before != status:
        review.status = status
        review.moderated_at = None if status == "pending" else ctx.now
        review.moderated_by = None if status == "pending" else staff.name
        audit.record(ctx, staff.id, "reviews.moderate", f"review:{review.id}", {"from": before, "to": status})
        await ctx.session.commit()
    row = (await ctx.session.execute(select(Customer.name, Order.reference).join(Order, Order.customer_id == Customer.id).where(Order.id == review.order_id))).one()
    return admin_dto(review, row[0], row[1])


async def public_feed(ctx: Ctx) -> dict[str, Any]:
    """What the website may show: approved reviews, only while the homepage switch is on."""
    empty = {"enabled": False, "reviews": [], "summary": {"count": 0, "average": 0}}
    if not (await homepage_state(ctx))["enabled"]:
        return empty
    rows = (
        await ctx.session.execute(
            select(OrderReview, Customer.name).join(Customer, Customer.id == OrderReview.customer_id).where(OrderReview.status == "approved").order_by(OrderReview.created_at.desc(), OrderReview.id.desc()).limit(PUBLIC_LIMIT)
        )
    ).all()
    count, avg = (await ctx.session.execute(select(func.count(), func.avg(OrderReview.rating)).where(OrderReview.status == "approved"))).one()
    return {
        "enabled": True,
        "reviews": [{"rating": r.rating, "headline": r.headline, "reflections": r.reflections, "name": display_name(name), "createdAt": iso(r.created_at)} for r, name in rows],
        "summary": {"count": count, "average": round(float(avg), 1) if avg is not None else 0},
    }
