"""Admin Subscriptions module: every customer's meal plan, with pause / resume / skip / cancel for staff.

A subscription is a MealPlan row. It is a record only: nothing is billed and no order is created automatically yet, so
there is no payment status or "retry payment" here. Staff actions reuse the rules the customer's own account follows.
"""

from typing import Any

from sqlalchemy import func, or_, select

from app.core.context import Ctx
from app.core.http import ApiError
from app.models import Customer, MealPlan, Staff
from app.services import audit
from app.services.account_features import change_plan
from app.services.csvutil import pounds, to_csv
from app.utils.dates import iso

PAGE_SIZE = 20
STATUSES = ("active", "paused", "cancelled")
ACTIONS = {"active": ("pause", "skip", "cancel"), "paused": ("resume", "cancel"), "cancelled": ()}
ACTION_LABELS = {"pause": "Pause", "resume": "Resume", "skip": "Skip next box", "cancel": "Cancel"}


def reference(p: MealPlan) -> str:
    return f"SUB-{p.id:04d}"


def dto(p: MealPlan, customer: Customer) -> dict[str, Any]:
    return {
        "id": p.id,
        "reference": reference(p),
        "name": p.name,
        "customer": {"id": customer.id, "name": customer.name, "email": customer.email},
        "frequencyLabel": p.frequency_label,
        "intervalDays": p.interval_days,
        "meals": p.meals,
        "pricePence": p.price_pence,
        "status": p.status,
        "since": iso(p.since),
        "nextBox": iso(p.next_box) if p.status == "active" else None,
        "actions": [{"value": a, "label": ACTION_LABELS[a]} for a in ACTIONS.get(p.status, ())],
        "updatedAt": iso(p.updated_at),
    }


def _filtered(q: str, status: str):
    stmt = select(MealPlan, Customer).join(Customer, Customer.id == MealPlan.customer_id)
    if status in STATUSES:
        stmt = stmt.where(MealPlan.status == status)
    needle = q.strip()[:80]
    if needle:
        like = f"%{needle.replace('%', r'\%').replace('_', r'\_')}%"
        conds = [Customer.name.ilike(like), Customer.email.ilike(like), MealPlan.name.ilike(like)]
        digits = needle.upper().removeprefix("SUB-").lstrip("0")
        if digits.isdigit() and len(digits) <= 9:
            conds.append(MealPlan.id == int(digits))
        stmt = stmt.where(or_(*conds))
    return stmt


async def list_page(ctx: Ctx, q: str, status: str, page: int) -> dict[str, Any]:
    stmt = _filtered(q, status)
    total = int(await ctx.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    rows = (await ctx.session.execute(stmt.order_by(MealPlan.id.desc()).limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE))).all()
    counts = dict((await ctx.session.execute(select(MealPlan.status, func.count()).group_by(MealPlan.status))).all())
    return {
        "subscriptions": [dto(p, c) for p, c in rows],
        "total": total,
        "page": page,
        "pages": max(1, -(-total // PAGE_SIZE)),
        "counts": {s: int(counts.get(s, 0)) for s in STATUSES},
    }


async def export_csv(ctx: Ctx, q: str, status: str) -> tuple[str, int]:
    rows = (await ctx.session.execute(_filtered(q, status).order_by(MealPlan.id.desc()).limit(5000))).all()
    header = ["Reference", "Plan", "Customer", "Email", "Frequency", "Meals", "Price (GBP)", "Status", "Since", "Next box"]
    body = [
        [reference(p), p.name, c.name, c.email, p.frequency_label, p.meals, pounds(p.price_pence), p.status, iso(p.since), iso(p.next_box) if p.status == "active" else ""]
        for p, c in rows
    ]
    return to_csv(header, body), len(rows)


async def act(ctx: Ctx, staff: Staff, plan_id: int, action: str) -> dict[str, Any]:
    plan = await ctx.session.get(MealPlan, plan_id)
    if not plan:
        raise ApiError("That subscription no longer exists.", 404)
    if action not in ACTION_LABELS or action not in ACTIONS.get(plan.status, ()):
        raise ApiError(f"A {plan.status} subscription can't be changed that way.", 409)
    before = plan.status
    await change_plan(ctx, plan.customer_id, plan_id, action)
    audit.record(ctx, staff.id, f"subscriptions.{action}", reference(plan), {"from": before, "to": plan.status, "customerId": plan.customer_id})
    customer = await ctx.session.get(Customer, plan.customer_id)
    assert customer is not None
    return dto(plan, customer)
