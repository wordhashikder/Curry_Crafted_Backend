"""Promotions: promo codes with campaign rules.

`check` is what the basket and checkout use (the server is the only authority on whether a code applies and how
much it takes off). The admin functions create, change, switch on/off and report on codes. A code is never deleted, so
past orders keep their history; "disable" stops it working immediately.
"""

import re
from typing import Any

from sqlalchemy import func, or_, select

from app.core.context import Ctx
from app.core.http import ApiError, invalid_fields
from app.models import Order, PromoCode, Staff
from app.services import audit
from app.utils.coerce import format_price, js_trim, whole
from app.utils.dates import LONDON, iso

PAGE_SIZE = 20
SCOPES = {"all": "Everything", "products": "Products only", "bundles": "Bundles only"}
CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{2,39}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PENDING_HOLD_HOURS = 2  # an unpaid, un-cancelled order counts against a limit for this long


def today(ctx: Ctx) -> str:
    return ctx.now.astimezone(LONDON).date().isoformat()


def _uses_cond(ctx: Ctx):
    """Orders that count as a use of a code: paid ones, plus very recent unpaid ones still being paid for."""
    from datetime import timedelta

    return or_(Order.payment_status == "paid", (Order.payment_status == "unpaid") & (Order.status == "pending_payment") & (Order.created_at > ctx.now - timedelta(hours=PENDING_HOLD_HOURS)))


async def used_count(ctx: Ctx, code: str, customer_id: int | None = None) -> int:
    stmt = select(func.count()).select_from(Order).where(Order.promo_code == code, _uses_cond(ctx))
    if customer_id:
        stmt = stmt.where(Order.customer_id == customer_id)
    return int(await ctx.session.scalar(stmt) or 0)


def state(ctx: Ctx, p: PromoCode, used: int) -> str:
    d = today(ctx)
    if not p.active:
        return "disabled"
    if p.ends_on and d > p.ends_on:
        return "expired"
    if p.usage_limit is not None and used >= p.usage_limit:
        return "used_up"
    if p.starts_on and d < p.starts_on:
        return "scheduled"
    return "active"


async def check(ctx: Ctx, p: PromoCode, subtotal_pence: int, lines: list[dict[str, Any]], customer_id: int | None) -> dict[str, Any]:
    """{"error": message | None, "basePence": the part of the basket the discount applies to}."""
    d = today(ctx)
    if p.starts_on and d < p.starts_on:
        return {"error": "That code isn't valid yet.", "basePence": 0}
    if p.ends_on and d > p.ends_on:
        return {"error": "That code has expired.", "basePence": 0}
    if subtotal_pence < p.min_spend_pence:
        return {"error": f"Spend {format_price(p.min_spend_pence)} or more to use {p.code}.", "basePence": 0}
    if p.scope == "all":
        base = subtotal_pence
    else:
        kind = "bundle" if p.scope == "bundles" else "product"
        base = sum(ln["lineTotalPence"] for ln in lines if ln["purchasable"] and ln["type"] == kind)
        if base <= 0:
            return {"error": f"{p.code} only applies to {'bundles' if p.scope == 'bundles' else 'individual products'}.", "basePence": 0}
    if p.usage_limit is not None and await used_count(ctx, p.code) >= p.usage_limit:
        return {"error": "That code has been fully redeemed.", "basePence": 0}
    if p.new_customers_only:
        if not customer_id:
            return {"error": "Sign in to use this code. It's for new customers.", "basePence": 0}
        previous = await ctx.session.scalar(select(func.count()).select_from(Order).where(Order.customer_id == customer_id, Order.payment_status == "paid"))
        if previous:
            return {"error": "This code is for new customers only.", "basePence": 0}
    if p.per_customer_limit is not None:
        if not customer_id:
            return {"error": "Sign in to use this code.", "basePence": 0}
        if await used_count(ctx, p.code, customer_id) >= p.per_customer_limit:
            return {"error": "You've already used this code.", "basePence": 0}
    return {"error": None, "basePence": base}


# ---------------------------------------------------------------------- admin


def _value_label(p: PromoCode) -> str:
    return f"{p.value}%" if p.kind == "percent" else format_price(p.value)


def dto(ctx: Ctx, p: PromoCode, used: int) -> dict[str, Any]:
    return {
        "code": p.code,
        "kind": p.kind,
        "value": p.value,
        "valueLabel": _value_label(p),
        "description": p.description,
        "scope": p.scope,
        "scopeLabel": SCOPES.get(p.scope, p.scope),
        "minSpendPence": p.min_spend_pence,
        "newCustomersOnly": p.new_customers_only,
        "startsOn": p.starts_on,
        "endsOn": p.ends_on,
        "usageLimit": p.usage_limit,
        "perCustomerLimit": p.per_customer_limit,
        "used": used,
        "active": p.active,
        "status": state(ctx, p, used),
    }


async def _uses_by_code(ctx: Ctx, codes: list[str]) -> dict[str, int]:
    if not codes:
        return {}
    rows = await ctx.session.execute(select(Order.promo_code, func.count()).where(Order.promo_code.in_(codes), _uses_cond(ctx)).group_by(Order.promo_code))
    return {c: int(n) for c, n in rows.all()}


async def list_admin(ctx: Ctx, q: str, status: str, page: int) -> dict[str, Any]:
    conds = []
    if q.strip():
        like = f"%{q.strip()[:60].replace('%', r'\%').replace('_', r'\_')}%"
        conds.append(or_(PromoCode.code.ilike(like), PromoCode.description.ilike(like)))
    rows = (await ctx.session.scalars(select(PromoCode).where(*conds).order_by(PromoCode.created_at.desc().nulls_last(), PromoCode.code))).all()
    used = await _uses_by_code(ctx, [r.code for r in rows])
    items = [dto(ctx, r, used.get(r.code, 0)) for r in rows]
    counts = {"all": len(items)}
    for s in ("active", "scheduled", "expired", "disabled", "used_up"):
        counts[s] = sum(1 for i in items if i["status"] == s)
    if status in counts and status != "all":
        items = [i for i in items if i["status"] == status]
    total = len(items)
    start = (page - 1) * PAGE_SIZE
    return {"promotions": items[start : start + PAGE_SIZE], "total": total, "page": page, "pages": max(1, -(-total // PAGE_SIZE)), "counts": counts}


async def _get(ctx: Ctx, code: str, *, lock: bool = False) -> PromoCode:
    p = await ctx.session.get(PromoCode, code.upper(), with_for_update=lock)
    if not p:
        raise ApiError("That promotion no longer exists.", 404)
    return p


async def detail(ctx: Ctx, code: str) -> dict[str, Any]:
    p = await _get(ctx, code)
    used = (await _uses_by_code(ctx, [p.code])).get(p.code, 0)
    rows = (await ctx.session.execute(select(Order).where(Order.promo_code == p.code, _uses_cond(ctx)).order_by(Order.created_at.desc()).limit(25))).scalars().all()
    return {
        "promotion": dto(ctx, p, used),
        "redemptions": [{"orderId": o.id, "orderRef": o.reference, "customer": o.name, "discountPence": o.discount_pence, "paid": o.payment_status == "paid", "createdAt": iso(o.created_at)} for o in rows],
    }


def _validate(ctx: Ctx, body: dict[str, Any], *, creating: bool) -> dict[str, Any]:
    fields: dict[str, str] = {}
    out: dict[str, Any] = {}
    if creating:
        code = js_trim(body["code"]).upper() if isinstance(body.get("code"), str) else ""
        if not CODE_RE.match(code):
            fields["code"] = "Use 3-40 letters, numbers, dashes or underscores (for example WELCOME10)."
        out["code"] = code
    kind = body.get("kind")
    if kind not in ("percent", "fixed"):
        fields["kind"] = "Choose percentage or fixed amount."
    value = whole(body.get("value")) if not isinstance(body.get("value"), bool) else None
    if kind == "percent" and (value is None or not 1 <= value <= 100):
        fields["value"] = "A percentage must be between 1 and 100."
    elif kind == "fixed" and (value is None or not 1 <= value <= 100_000):
        fields["value"] = "A fixed discount must be between £0.01 and £1,000."
    out.update(kind=kind, value=value)
    scope = body.get("scope", "all")
    if scope not in SCOPES:
        fields["scope"] = "Choose what the code applies to."
    out["scope"] = scope
    minimum = whole(body.get("minSpendPence", 0)) if not isinstance(body.get("minSpendPence", 0), bool) else None
    if minimum is None or not 0 <= minimum <= 1_000_000:
        fields["minSpendPence"] = "Enter a minimum spend between £0 and £10,000."
    out["min_spend_pence"] = minimum
    desc = js_trim(body["description"])[:200] if isinstance(body.get("description"), str) else ""
    out["description"] = desc
    new_only = body.get("newCustomersOnly", False)
    if not isinstance(new_only, bool):
        fields["newCustomersOnly"] = "Choose yes or no."
    out["new_customers_only"] = bool(new_only)
    for key, label in (("startsOn", "start"), ("endsOn", "end")):
        v = body.get(key)
        if v in (None, ""):
            out["starts_on" if key == "startsOn" else "ends_on"] = None
        elif isinstance(v, str) and DATE_RE.match(v) and _real_date(v):
            out["starts_on" if key == "startsOn" else "ends_on"] = v
        else:
            fields[key] = f"Enter a valid {label} date."
    if out.get("starts_on") and out.get("ends_on") and out["ends_on"] < out["starts_on"] and "endsOn" not in fields:
        fields["endsOn"] = "The end date can't be before the start date."
    if creating and out.get("ends_on") and out["ends_on"] < today(ctx) and "endsOn" not in fields:
        fields["endsOn"] = "The end date can't be in the past."
    for key, col, hi in (("usageLimit", "usage_limit", 1_000_000), ("perCustomerLimit", "per_customer_limit", 100)):
        v = body.get(key)
        if v in (None, ""):
            out[col] = None
        else:
            n = whole(v) if not isinstance(v, bool) else None
            if n is None or not 1 <= n <= hi:
                fields[key] = f"Enter a whole number from 1 to {hi:,}, or leave it empty for no limit."
            out[col] = n
    if fields:
        raise invalid_fields(fields)
    return out


def _real_date(value: str) -> bool:
    from datetime import date

    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


async def create(ctx: Ctx, staff: Staff, body: dict[str, Any]) -> dict[str, Any]:
    clean = _validate(ctx, body, creating=True)
    if await ctx.session.get(PromoCode, clean["code"]):
        raise invalid_fields({"code": "That code already exists. Codes can't be reused: pick another."})
    p = PromoCode(**clean, active=True, created_at=ctx.now)
    ctx.session.add(p)
    await ctx.session.flush()
    audit.record(ctx, staff.id, "promotion.create", p.code, {k: v for k, v in clean.items() if k != "code"})
    return dto(ctx, p, 0)


async def update(ctx: Ctx, staff: Staff, code: str, body: dict[str, Any]) -> dict[str, Any]:
    p = await _get(ctx, code, lock=True)
    clean = _validate(ctx, {**body, "code": p.code}, creating=False)
    clean.pop("code", None)
    before = {k: getattr(p, k) for k in clean}
    for k, v in clean.items():
        setattr(p, k, v)
    audit.record(ctx, staff.id, "promotion.update", p.code, {"before": before, "after": clean})
    used = (await _uses_by_code(ctx, [p.code])).get(p.code, 0)
    return dto(ctx, p, used)


async def set_active(ctx: Ctx, staff: Staff, code: str, active: Any) -> dict[str, Any]:
    if not isinstance(active, bool):
        raise ApiError("Invalid value.", 422)
    p = await _get(ctx, code, lock=True)
    if active and p.ends_on and today(ctx) > p.ends_on:
        raise ApiError("Expired campaigns can't be switched back on. Create a new promotion instead.", 409)
    if p.active != active:
        p.active = active
        audit.record(ctx, staff.id, "promotion.enable" if active else "promotion.disable", p.code)
    used = (await _uses_by_code(ctx, [p.code])).get(p.code, 0)
    return dto(ctx, p, used)
