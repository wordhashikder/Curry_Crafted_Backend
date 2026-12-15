"""Admin Loyalty and Referrals: reward rules, the points ledger, manual adjustments and referral activity.

The rules are the same store_config values the basket, checkout and customer account already use, so editing them here
changes the website straight away. Values are validated, stored as whole numbers and every change is audit-logged.
Referral rewards are released once per referred customer (a unique constraint plus the registered -> qualified step).
"""

from typing import Any

from sqlalchemy import func, or_, select

from app.core.context import Ctx
from app.core.http import ApiError, invalid_fields
from app.models import Customer, Order, Referral, RewardTransaction, Staff
from app.services import audit, notifications
from app.services.csvutil import to_csv
from app.services.delivery_settings import load_row
from app.services.settings import STORE_CONFIG_KEY, write_setting
from app.utils.coerce import js_trim, text, whole
from app.utils.dates import add_months, iso

PAGE_SIZE = 20
KINDS = {"earn": "Earn", "redeem": "Redeem", "referral": "Referral", "adjustment": "Adjustment"}
MAX_ADJUST = 10_000


def read_rules(config: dict[str, Any]) -> dict[str, Any]:
    r, f = config["rewards"], config["referral"]
    return {
        "rewards": {
            "pointsPerPound": r["pointsPerPound"],
            "pointValuePence": r["pointValuePence"],
            "minRedeemPoints": r["minRedeemPoints"],
            "expiryMonths": r["expiryMonths"],
            "doublePoints": {"active": bool(r["doublePoints"]["active"]), "label": r["doublePoints"]["label"]},
        },
        "referral": {"referrerPoints": f["referrerPoints"], "friendPoints": f["friendPoints"], "minQualifyingOrderPence": f["minQualifyingOrderPence"]},
    }


def _int(value: Any, lo: int, hi: int) -> int | None:
    n = whole(value) if not isinstance(value, bool) else None
    return n if n is not None and lo <= n <= hi else None


def validate_rules(body: dict[str, Any]) -> dict[str, Any]:
    rewards = body.get("rewards") if isinstance(body.get("rewards"), dict) else {}
    referral = body.get("referral") if isinstance(body.get("referral"), dict) else {}
    double = rewards.get("doublePoints") if isinstance(rewards.get("doublePoints"), dict) else {}
    fields: dict[str, str] = {}
    out: dict[str, Any] = {"rewards": {}, "referral": {}}
    spec = (
        ("rewards", rewards, "pointsPerPound", 0, 100, "Points per £1 must be a whole number from 0 to 100."),
        ("rewards", rewards, "pointValuePence", 1, 1000, "Point value must be 1p to £10."),
        ("rewards", rewards, "minRedeemPoints", 0, 100_000, "Minimum points to redeem must be 0 to 100,000."),
        ("rewards", rewards, "expiryMonths", 1, 60, "Points expiry must be 1 to 60 months."),
        ("referral", referral, "referrerPoints", 0, 10_000, "Referrer reward must be 0 to 10,000 points."),
        ("referral", referral, "friendPoints", 0, 10_000, "Friend reward must be 0 to 10,000 points."),
        ("referral", referral, "minQualifyingOrderPence", 0, 100_000, "Qualifying spend must be £0 to £1,000."),
    )
    for group, src, key, lo, hi, message in spec:
        n = _int(src.get(key), lo, hi)
        if n is None:
            fields[f"{group}.{key}"] = message
        else:
            out[group][key] = n
    if not isinstance(double.get("active"), bool):
        fields["rewards.doublePoints.active"] = "Choose on or off."
    label = text(double.get("label"), 80)
    if double.get("active") is True and len(label) < 3:
        fields["rewards.doublePoints.label"] = "Describe the campaign shown to customers (at least 3 characters)."
    if fields:
        raise invalid_fields(fields)
    out["rewards"]["doublePoints"] = {"active": double["active"], "label": label or "Bonus points campaign"}
    return out


async def save_rules(ctx: Ctx, staff: Staff, body: dict[str, Any]) -> dict[str, Any]:
    clean = validate_rules(body)
    row = await load_row(ctx, lock=True)
    config = dict(row.value)
    before = read_rules(config)
    config["rewards"] = {**config.get("rewards", {}), **clean["rewards"]}
    config["referral"] = {**config.get("referral", {}), **clean["referral"]}
    await write_setting(ctx.session, STORE_CONFIG_KEY, config, staff.name)
    after = read_rules(config)
    audit.record(ctx, staff.id, "loyalty.rules", None, {"before": before, "after": after})
    return after


# ---------------------------------------------------------------------- overview and ledger


async def overview(ctx: Ctx) -> dict[str, Any]:
    t = RewardTransaction
    issued = int(await ctx.session.scalar(select(func.coalesce(func.sum(t.points), 0)).where(t.points > 0)) or 0)
    redeemed = int(await ctx.session.scalar(select(func.coalesce(func.sum(-t.points), 0)).where(t.kind == "redeem")) or 0)
    redemptions = int(await ctx.session.scalar(select(func.count()).select_from(t).where(t.kind == "redeem")) or 0)
    per_customer = select(func.greatest(func.sum(t.points), 0).label("bal")).group_by(t.customer_id).subquery()
    outstanding = int(await ctx.session.scalar(select(func.coalesce(func.sum(per_customer.c.bal), 0))) or 0)
    holders = int(await ctx.session.scalar(select(func.count()).select_from(per_customer).where(per_customer.c.bal > 0)) or 0)
    rules = read_rules(ctx.config)
    value = rules["rewards"]["pointValuePence"]
    return {
        "rules": rules,
        "stats": {"issued": issued, "redeemed": redeemed, "redemptions": redemptions, "outstanding": outstanding, "outstandingValuePence": outstanding * value, "holders": holders},
    }


def _ledger_filters(q: str, kind: str):
    conds = []
    if q.strip():
        like = f"%{q.strip()[:80].replace('%', r'\%').replace('_', r'\_')}%"
        conds.append(or_(Customer.name.ilike(like), Customer.email.ilike(like), RewardTransaction.description.ilike(like), Order.reference.ilike(like)))
    if kind in KINDS:
        conds.append(RewardTransaction.kind == kind)
    return conds


def _tx_dto(ctx: Ctx, t: RewardTransaction, c: Customer, order_ref: str | None, by: str | None) -> dict[str, Any]:
    expired = bool(t.points > 0 and t.expires_at and t.expires_at < ctx.now)
    return {
        "id": t.id,
        "ref": f"LT-{t.id:05d}",
        "customer": {"id": c.id, "name": c.name, "email": c.email},
        "kind": t.kind,
        "kindLabel": KINDS.get(t.kind, t.kind.title()),
        "points": t.points,
        "orderRef": order_ref,
        "description": t.description,
        "by": by,
        "status": "expired" if expired else "completed",
        "createdAt": iso(t.created_at),
        "expiresAt": iso(t.expires_at),
    }


def _ledger_query(conds):
    return (
        select(RewardTransaction, Customer, Order.reference, Staff.name)
        .join(Customer, Customer.id == RewardTransaction.customer_id)
        .outerjoin(Order, Order.id == RewardTransaction.order_id)
        .outerjoin(Staff, Staff.id == RewardTransaction.created_by)
        .where(*conds)
    )


async def ledger(ctx: Ctx, q: str, kind: str, page: int) -> dict[str, Any]:
    conds = _ledger_filters(q, kind)
    count_q = select(func.count()).select_from(RewardTransaction).join(Customer, Customer.id == RewardTransaction.customer_id).outerjoin(Order, Order.id == RewardTransaction.order_id).where(*conds)
    total = int(await ctx.session.scalar(count_q) or 0)
    rows = (await ctx.session.execute(_ledger_query(conds).order_by(RewardTransaction.created_at.desc(), RewardTransaction.id.desc()).limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE))).all()
    return {"transactions": [_tx_dto(ctx, t, c, ref, by) for t, c, ref, by in rows], "total": total, "page": page, "pages": max(1, -(-total // PAGE_SIZE)), "kinds": [{"value": k, "label": v} for k, v in KINDS.items()]}


async def export_ledger(ctx: Ctx, q: str, kind: str) -> tuple[str, int]:
    rows = (await ctx.session.execute(_ledger_query(_ledger_filters(q, kind)).order_by(RewardTransaction.created_at.desc()).limit(5000))).all()
    header = ["Reference", "Customer", "Email", "Type", "Points", "Order", "Date", "Status", "Description"]
    body = []
    for t, c, ref, by in rows:
        d = _tx_dto(ctx, t, c, ref, by)
        body.append([d["ref"], c.name, c.email, d["kindLabel"], t.points, ref or "", d["createdAt"], d["status"], t.description])
    return to_csv(header, body), len(body)


async def adjust(ctx: Ctx, staff: Staff, body: dict[str, Any]) -> dict[str, Any]:
    cid, points = body.get("customerId"), body.get("points")
    reason = js_trim(body["reason"])[:200] if isinstance(body.get("reason"), str) else ""
    fields: dict[str, str] = {}
    if isinstance(cid, bool) or not isinstance(cid, int):
        fields["customerId"] = "Choose a customer."
    if isinstance(points, bool) or not isinstance(points, int) or points == 0 or abs(points) > MAX_ADJUST:
        fields["points"] = f"Enter points from 1 to {MAX_ADJUST:,}, positive to add or negative to take away."
    if len(reason) < 5:
        fields["reason"] = "Give a reason (at least 5 characters). It is saved with the adjustment."
    if fields:
        raise invalid_fields(fields)
    assert isinstance(cid, int) and isinstance(points, int)
    customer = await ctx.session.scalar(select(Customer).where(Customer.id == cid).with_for_update())  # serialises adjustments per customer
    if not customer:
        raise ApiError("That customer no longer exists.", 404)
    balance = int(await ctx.session.scalar(select(func.coalesce(func.sum(RewardTransaction.points), 0)).where(RewardTransaction.customer_id == cid)) or 0)
    if balance + points < 0:
        raise invalid_fields({"points": f"This would take the balance below zero (they have {max(0, balance):,} points)."})
    expires = add_months(ctx.now, ctx.config["rewards"]["expiryMonths"]) if points > 0 else None
    tx = RewardTransaction(customer_id=cid, order_id=None, kind="adjustment", points=points, description=f"Adjustment by Curry Crafted: {reason}", expires_at=expires, created_at=ctx.now, created_by=staff.id)
    ctx.session.add(tx)
    await ctx.session.flush()
    if points > 0:
        await notifications.points_added(ctx, cid, tx.id, points, tx.description, ctx.now)
    audit.record(ctx, staff.id, "loyalty.adjust", customer.email, {"points": points, "reason": reason, "balanceAfter": balance + points})
    return {"ref": f"LT-{tx.id:05d}", "balance": balance + points}


# ---------------------------------------------------------------------- referrals


def _status(r: Referral) -> str:
    return "rewarded" if r.status == "qualified" else "pending"


async def referrals(ctx: Ctx, q: str, page: int) -> dict[str, Any]:
    rules = read_rules(ctx.config)["referral"]
    referrer, referee = Customer.__table__.alias("referrer"), Customer.__table__.alias("referee")
    conds = []
    if q.strip():
        like = f"%{q.strip()[:80].replace('%', r'\%').replace('_', r'\_')}%"
        conds.append(or_(referrer.c.name.ilike(like), referee.c.name.ilike(like), referrer.c.referral_code.ilike(like), referrer.c.email.ilike(like)))
    base = select(Referral, referrer.c.name, referrer.c.referral_code, referee.c.name).join(referrer, referrer.c.id == Referral.referrer_id).join(referee, referee.c.id == Referral.referred_id).where(*conds)
    total = int(await ctx.session.scalar(select(func.count()).select_from(base.subquery())) or 0)
    rows = (await ctx.session.execute(base.order_by(Referral.created_at.desc(), Referral.id.desc()).limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE))).all()
    activity = [
        {
            "id": r.id,
            "referrer": a,
            "code": code,
            "referee": b,
            "status": _status(r),
            "reward": f"{r.reward_points} pts + {rules['friendPoints']} pts for the friend" if r.status == "qualified" else f"Pending a qualifying order (£{rules['minQualifyingOrderPence'] / 100:,.2f}+)",
            "createdAt": iso(r.created_at),
            "qualifiedAt": iso(r.qualified_at),
        }
        for r, a, code, b in rows
    ]
    top = (
        await ctx.session.execute(
            select(Customer.id, Customer.name, Customer.referral_code, func.count(Referral.id), func.count(Referral.id).filter(Referral.status == "qualified"))
            .join(Referral, Referral.referrer_id == Customer.id)
            .group_by(Customer.id)
            .order_by(func.count(Referral.id).desc(), Customer.id)
            .limit(6)
        )
    ).all()
    totals = (await ctx.session.execute(select(func.count(), func.count().filter(Referral.status == "qualified")).select_from(Referral))).one()
    return {
        "rules": read_rules(ctx.config),
        "codes": [{"customerId": i, "customer": n, "code": c, "uses": int(u), "rewarded": int(rw)} for i, n, c, u, rw in top],
        "totals": {"referrals": int(totals[0]), "rewarded": int(totals[1])},
        "activity": activity,
        "total": total,
        "page": page,
        "pages": max(1, -(-total // PAGE_SIZE)),
    }


async def export_referrals(ctx: Ctx) -> tuple[str, int]:
    referrer, referee = Customer.__table__.alias("referrer"), Customer.__table__.alias("referee")
    rows = (
        await ctx.session.execute(
            select(Referral, referrer.c.name, referrer.c.referral_code, referee.c.name)
            .join(referrer, referrer.c.id == Referral.referrer_id)
            .join(referee, referee.c.id == Referral.referred_id)
            .order_by(Referral.created_at.desc())
            .limit(5000)
        )
    ).all()
    header = ["Referrer", "Code", "Referee", "Status", "Referrer reward (points)", "Date", "Qualified"]
    body = [[a, code, b, _status(r), r.reward_points, iso(r.created_at), iso(r.qualified_at) or ""] for r, a, code, b in rows]
    return to_csv(header, body), len(body)
