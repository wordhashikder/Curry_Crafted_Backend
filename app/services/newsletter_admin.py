"""Admin Newsletter: subscribers with their consent record, unsubscribe tracking and export.

People are only ever added by signing up with the consent box ticked (website form). Staff can unsubscribe someone
(for example on request) but cannot add anyone, so a subscriber always has a consent date.
"""

from typing import Any

from sqlalchemy import func, select

from app.core.context import Ctx
from app.core.http import ApiError
from app.models import NewsletterSubscriber, Staff
from app.services import audit
from app.services.csvutil import to_csv
from app.utils.dates import iso

PAGE_SIZE = 25
STATUSES = ("subscribed", "unsubscribed")
SOURCES = {"website": "Website footer", "checkout": "Checkout", "account": "Customer account", "contact": "Contact page"}


def _filters(q: str, status: str):
    conds = []
    if q.strip():
        conds.append(NewsletterSubscriber.email.ilike(f"%{q.strip()[:80].replace('%', r'\%').replace('_', r'\_')}%"))
    if status in STATUSES:
        conds.append(NewsletterSubscriber.status == status)
    return conds


def dto(s: NewsletterSubscriber) -> dict[str, Any]:
    return {
        "id": s.id,
        "email": s.email,
        "status": s.status,
        "consent": s.consented_at is not None,
        "consentedAt": iso(s.consented_at),
        "source": s.source,
        "sourceLabel": SOURCES.get(s.source, s.source.replace("_", " ").title()),
        "joinedAt": iso(s.created_at),
        "unsubscribedAt": iso(s.unsubscribed_at),
    }


async def list_page(ctx: Ctx, q: str, status: str, page: int) -> dict[str, Any]:
    conds = _filters(q, status)
    total = int(await ctx.session.scalar(select(func.count()).select_from(NewsletterSubscriber).where(*conds)) or 0)
    rows = (await ctx.session.scalars(select(NewsletterSubscriber).where(*conds).order_by(NewsletterSubscriber.created_at.desc(), NewsletterSubscriber.id.desc()).limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE))).all()
    by = {s: int(n) for s, n in (await ctx.session.execute(select(NewsletterSubscriber.status, func.count()).group_by(NewsletterSubscriber.status))).all()}
    return {
        "subscribers": [dto(r) for r in rows],
        "total": total,
        "page": page,
        "pages": max(1, -(-total // PAGE_SIZE)),
        "counts": {"all": sum(by.values()), "subscribed": by.get("subscribed", 0), "unsubscribed": by.get("unsubscribed", 0)},
    }


async def export_csv(ctx: Ctx, q: str, status: str) -> tuple[str, int]:
    rows = (await ctx.session.scalars(select(NewsletterSubscriber).where(*_filters(q, status)).order_by(NewsletterSubscriber.created_at.desc()).limit(20000))).all()
    header = ["Email", "Status", "Consent given", "Source", "Joined", "Unsubscribed"]
    body = [[r.email, r.status, iso(r.consented_at) or "", dto(r)["sourceLabel"], iso(r.created_at), iso(r.unsubscribed_at) or ""] for r in rows]
    return to_csv(header, body), len(body)


async def set_status(ctx: Ctx, staff: Staff, sub_id: int, status: Any) -> dict[str, Any]:
    if status != "unsubscribed":
        raise ApiError("Staff can unsubscribe a subscriber. People re-subscribe themselves on the website.", 422)
    row = await ctx.session.scalar(select(NewsletterSubscriber).where(NewsletterSubscriber.id == sub_id).with_for_update())
    if not row:
        raise ApiError("That subscriber no longer exists.", 404)
    if row.status != "unsubscribed":
        row.status, row.unsubscribed_at = "unsubscribed", ctx.now
        audit.record(ctx, staff.id, "newsletter.unsubscribe", row.email)
    return dto(row)
