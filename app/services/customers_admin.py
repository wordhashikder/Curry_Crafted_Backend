"""Admin Customers module: customer list and profiles, account activation, internal notes, guest orders.

Customers are real registered accounts. Deactivating one blocks sign-in and ends its sessions; it never deletes orders,
points or history. Internal notes are staff-only and are never part of any storefront response.
"""

from typing import Any

from sqlalchemy import delete, func, or_, select

from app.core.context import Ctx
from app.core.http import ApiError, invalid_fields
from app.models import Address, Customer, CustomerNote, CustomerSession, GroupOrder, MealPlan, Order, Referral, RewardTransaction, Staff
from app.services import audit, orders_admin
from app.services.csvutil import pounds, to_csv
from app.utils.coerce import text
from app.utils.dates import iso

PAGE_SIZE = 20
ACCOUNT_FILTERS = ("active", "deactivated")
MARKETING_FILTERS = ("opted_in", "no_consent")


def _like(q: str) -> str:
    return f"%{q.strip()[:80].replace('%', r'\%').replace('_', r'\_')}%"


def _credit_pence(ctx: Ctx, points: int) -> int:
    return max(0, points) * int(ctx.config["rewards"]["pointValuePence"])


def _filters(q: str, account: str, marketing: str):
    conds = []
    if q.strip():
        like = _like(q)
        conds.append(or_(Customer.name.ilike(like), Customer.email.ilike(like), Customer.phone.ilike(like), Customer.referral_code.ilike(like)))
    if account == "active":
        conds.append(Customer.active.is_(True))
    elif account == "deactivated":
        conds.append(Customer.active.is_(False))
    if marketing == "opted_in":
        conds.append(Customer.marketing_email.is_(True))
    elif marketing == "no_consent":
        conds.append(Customer.marketing_email.is_(False))
    return conds


def _row_query(conds):
    orders = select(func.count()).where(Order.customer_id == Customer.id, Order.payment_status == "paid").correlate(Customer).scalar_subquery()
    points = select(func.coalesce(func.sum(RewardTransaction.points), 0)).where(RewardTransaction.customer_id == Customer.id).correlate(Customer).scalar_subquery()
    return select(Customer, orders.label("orders"), points.label("points")).where(*conds)


def _row_dto(ctx: Ctx, c: Customer, orders: int, points: int) -> dict[str, Any]:
    pts = max(0, int(points or 0))
    return {
        "id": c.id,
        "name": c.name,
        "email": c.email,
        "phone": c.phone,
        "registeredAt": iso(c.created_at),
        "orders": int(orders or 0),
        "points": pts,
        "creditPence": _credit_pence(ctx, pts),
        "marketing": c.marketing_email,
        "active": c.active,
        "referralCode": c.referral_code,
    }


async def list_page(ctx: Ctx, q: str, account: str, marketing: str, page: int) -> dict[str, Any]:
    conds = _filters(q, account, marketing)
    total = int(await ctx.session.scalar(select(func.count()).select_from(Customer).where(*conds)) or 0)
    rows = (await ctx.session.execute(_row_query(conds).order_by(Customer.created_at.desc(), Customer.id.desc()).limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE))).all()
    counts = {k: int(v) for k, v in (await ctx.session.execute(select(Customer.active, func.count()).group_by(Customer.active))).all()}
    return {
        "customers": [_row_dto(ctx, c, o, p) for c, o, p in rows],
        "total": total,
        "page": page,
        "pages": max(1, -(-total // PAGE_SIZE)),
        "counts": {"all": sum(counts.values()), "active": counts.get(True, 0), "deactivated": counts.get(False, 0)},
    }


async def export_csv(ctx: Ctx, q: str, account: str, marketing: str) -> tuple[str, int]:
    rows = (await ctx.session.execute(_row_query(_filters(q, account, marketing)).order_by(Customer.created_at.desc()).limit(5000))).all()
    header = ["Name", "Email", "Phone", "Registered", "Paid orders", "Loyalty points", "Credit (GBP)", "Marketing emails", "Account", "Referral code"]
    body = []
    for c, o, p in rows:
        d = _row_dto(ctx, c, o, p)
        body.append([d["name"], d["email"], d["phone"], d["registeredAt"], d["orders"], d["points"], pounds(d["creditPence"]), "Opted in" if d["marketing"] else "No consent", "Active" if d["active"] else "Deactivated", d["referralCode"]])
    return to_csv(header, body), len(body)


async def _get(ctx: Ctx, customer_id: int, *, lock: bool = False) -> Customer:
    stmt = select(Customer).where(Customer.id == customer_id)
    if lock:
        stmt = stmt.with_for_update()
    c = await ctx.session.scalar(stmt)
    if not c:
        raise ApiError("That customer no longer exists.", 404)
    return c


async def profile(ctx: Ctx, customer_id: int) -> dict[str, Any]:
    c = await _get(ctx, customer_id)
    pts = int(await ctx.session.scalar(select(func.coalesce(func.sum(RewardTransaction.points), 0)).where(RewardTransaction.customer_id == c.id)) or 0)
    paid = int(await ctx.session.scalar(select(func.count()).select_from(Order).where(Order.customer_id == c.id, Order.payment_status == "paid")) or 0)
    addresses = (await ctx.session.scalars(select(Address).where(Address.customer_id == c.id).order_by(Address.is_default.desc(), Address.id))).all()
    orders = (await ctx.session.scalars(select(Order).where(Order.customer_id == c.id).order_by(Order.created_at.desc()).limit(25))).all()
    plans = (await ctx.session.scalars(select(MealPlan).where(MealPlan.customer_id == c.id).order_by(MealPlan.id.desc()))).all()
    tx = (await ctx.session.scalars(select(RewardTransaction).where(RewardTransaction.customer_id == c.id).order_by(RewardTransaction.created_at.desc(), RewardTransaction.id.desc()).limit(15))).all()
    referred_by = await ctx.session.get(Customer, c.referred_by_id) if c.referred_by_id else None
    made = (
        await ctx.session.execute(select(Referral, Customer.name).join(Customer, Customer.id == Referral.referred_id).where(Referral.referrer_id == c.id).order_by(Referral.created_at.desc()))
    ).all()
    groups = (await ctx.session.scalars(select(GroupOrder).where(GroupOrder.owner_id == c.id).order_by(GroupOrder.opened_at.desc()))).all()
    notes = (await ctx.session.execute(select(CustomerNote, Staff.name).outerjoin(Staff, Staff.id == CustomerNote.staff_id).where(CustomerNote.customer_id == c.id).order_by(CustomerNote.created_at.desc(), CustomerNote.id.desc()))).all()
    return {
        "customer": {**_row_dto(ctx, c, paid, pts), "marketingSms": c.marketing_sms, "orderUpdates": c.order_updates},
        "addresses": [{"id": a.id, "label": a.label, "line": ", ".join(p for p in (a.line1, a.line2, a.city, a.postcode) if p), "default": a.is_default} for a in addresses],
        "orders": [{"id": o.id, "reference": o.reference, "totalPence": o.total_pence, "status": o.status, "statusLabel": orders_admin.STATUS_LABELS.get(o.status, o.status), "payment": o.payment_status, "fulfilment": o.fulfilment, "createdAt": iso(o.created_at)} for o in orders],
        "subscriptions": [{"id": p.id, "name": p.name, "status": p.status, "frequency": p.frequency_label, "pricePence": p.price_pence} for p in plans],
        "loyalty": [{"id": t.id, "ref": f"LT-{t.id:05d}", "kind": t.kind, "points": t.points, "description": t.description, "createdAt": iso(t.created_at)} for t in tx],
        "referrals": {
            "code": c.referral_code,
            "referredBy": {"id": referred_by.id, "name": referred_by.name} if referred_by else None,
            "made": [{"name": n, "status": r.status, "createdAt": iso(r.created_at)} for r, n in made],
        },
        "groupOrders": [{"id": g.id, "name": g.name, "status": g.status} for g in groups],
        "notes": [{"id": n.id, "body": n.body, "by": by, "createdAt": iso(n.created_at)} for n, by in notes],
    }


async def set_active(ctx: Ctx, staff: Staff, customer_id: int, active: Any) -> dict[str, Any]:
    if not isinstance(active, bool):
        raise ApiError("Invalid value.", 422)
    c = await _get(ctx, customer_id, lock=True)
    if c.active != active:
        c.active = active
        if not active:
            await ctx.session.execute(delete(CustomerSession).where(CustomerSession.customer_id == c.id))  # signs them out everywhere
        audit.record(ctx, staff.id, "customer.activate" if active else "customer.deactivate", c.email)
    return {"id": c.id, "active": c.active}


async def add_note(ctx: Ctx, staff: Staff, customer_id: int, body: Any) -> dict[str, Any]:
    c = await _get(ctx, customer_id)
    note = text(body, 1000)
    if len(note) < 2:
        raise invalid_fields({"body": "Write the note first."})
    row = CustomerNote(customer_id=c.id, staff_id=staff.id, body=note)
    ctx.session.add(row)
    await ctx.session.flush()
    await ctx.session.refresh(row)
    audit.record(ctx, staff.id, "customer.note", c.email)
    return {"id": row.id, "body": row.body, "by": staff.name, "createdAt": iso(row.created_at)}


# ---------------------------------------------------------------------- guest orders (orders placed without an account)


async def list_guest_orders(ctx: Ctx, q: str, status: str, payment: str, page: int) -> dict[str, Any]:
    conds = [Order.customer_id.is_(None), *orders_admin._filters(ctx, q, status, payment, "", "")]
    total = int(await ctx.session.scalar(select(func.count()).select_from(Order).where(*conds)) or 0)
    rows = (await ctx.session.scalars(select(Order).where(*conds).order_by(Order.created_at.desc(), Order.id.desc()).limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE))).all()
    counts = await orders_admin._item_counts(ctx, [o.id for o in rows])
    return {
        "orders": [orders_admin.dto(o, item_count=counts.get(o.id, 0)) for o in rows],
        "total": total,
        "page": page,
        "pages": max(1, -(-total // PAGE_SIZE)),
        "statuses": [{"value": s, "label": orders_admin.STATUS_LABELS[s]} for s in orders_admin.STATUS_FILTERS],
    }


async def export_guest_orders(ctx: Ctx, q: str, status: str, payment: str) -> tuple[str, int]:
    conds = [Order.customer_id.is_(None), *orders_admin._filters(ctx, q, status, payment, "", "")]
    rows = (await ctx.session.scalars(select(Order).where(*conds).order_by(Order.created_at.desc()).limit(5000))).all()
    header = ["Reference", "Placed", "Guest", "Email", "Phone", "Fulfilment", "Total (GBP)", "Status", "Payment"]
    body = [[o.reference, iso(o.created_at), o.name, o.email, o.phone, o.fulfilment, pounds(o.total_pence), o.status, o.payment_status] for o in rows]
    return to_csv(header, body), len(body)


async def guest_order_detail(ctx: Ctx, order_id: int) -> dict[str, Any]:
    o = await ctx.session.get(Order, order_id)
    if not o or o.customer_id is not None:
        raise ApiError("That guest order no longer exists.", 404)
    return await orders_admin.detail(ctx, order_id)
