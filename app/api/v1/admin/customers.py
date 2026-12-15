"""Admin Customers API: customer list and profiles, guest orders, loyalty and referrals.

    GET  /admin/customers?q=&account=&marketing=&page=     customers (newest first)        view_customers
    GET  /admin/customers/export                            CSV of the same filter
    GET  /admin/customers/{id}                              full profile with notes
    PUT  /admin/customers/{id}/active                       {"active": bool}                manage_customers
    POST /admin/customers/{id}/notes                        {"body"}                        manage_customers
    GET  /admin/guest-orders?q=&status=&payment=&page=      orders placed without an account (+ /export, /{id})
    GET  /admin/loyalty                                     rules, figures and bonus campaign   manage_loyalty
    PUT  /admin/loyalty/config                              reward and referral rules
    GET  /admin/loyalty/transactions?q=&kind=&page=         the points ledger (+ /export)
    POST /admin/loyalty/adjustments                         {"customerId","points","reason"}    adjust_loyalty
    GET  /admin/referrals?q=&page=                          codes and activity (+ /export)

Every change is audit-logged. Changes need a JSON body (CSRF protection, see deps.json_body).
"""

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import Response

from app.api.deps import get_ctx, json_body, require_staff
from app.core.context import Ctx
from app.core.http import respond
from app.core.permissions import ADJUST_LOYALTY, MANAGE_CUSTOMERS, MANAGE_LOYALTY, VIEW_CUSTOMERS
from app.models import Staff
from app.services import audit, customers_admin, loyalty_admin

router = APIRouter(prefix="/admin")
Id = Annotated[int, Path(ge=1, le=2_147_483_647)]
Page = Annotated[int, Query(ge=1, le=100_000)]
Q = Query("", max_length=80)


def _csv(text: str, name: str) -> Response:
    return Response(text, media_type="text/csv; charset=utf-8", headers={"content-disposition": f'attachment; filename="{name}"', "cache-control": "no-store"})


def _day() -> str:
    return date.today().isoformat()


# ---------------------------------------------------------------------- customers


@router.get("/customers")
async def list_customers(
    request: Request, q: str = Q, account: str = Query("", max_length=12), marketing: str = Query("", max_length=12), page: Page = 1, ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(VIEW_CUSTOMERS))
):
    return respond(request, await customers_admin.list_page(ctx, q, account, marketing, page))


@router.get("/customers/export")
async def export_customers(q: str = Q, account: str = Query("", max_length=12), marketing: str = Query("", max_length=12), ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(VIEW_CUSTOMERS))):
    text, n = await customers_admin.export_csv(ctx, q, account, marketing)
    audit.record(ctx, staff.id, "customers.export", None, {"rows": n})
    await ctx.session.commit()
    return _csv(text, f"curry-crafted-customers-{_day()}.csv")


@router.get("/customers/{customer_id}")
async def customer_profile(request: Request, customer_id: Id, ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(VIEW_CUSTOMERS))):
    return respond(request, await customers_admin.profile(ctx, customer_id))


@router.put("/customers/{customer_id}/active")
async def customer_active(request: Request, customer_id: Id, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_CUSTOMERS)), body: dict[str, Any] = Depends(json_body)):
    result = await customers_admin.set_active(ctx, staff, customer_id, body.get("active"))
    await ctx.session.commit()
    return respond(request, result)


@router.post("/customers/{customer_id}/notes")
async def customer_note(request: Request, customer_id: Id, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_CUSTOMERS)), body: dict[str, Any] = Depends(json_body)):
    note = await customers_admin.add_note(ctx, staff, customer_id, body.get("body"))
    await ctx.session.commit()
    return respond(request, {"note": note})


# ---------------------------------------------------------------------- guest orders


@router.get("/guest-orders")
async def guest_orders(
    request: Request, q: str = Q, status: str = Query("", max_length=20), payment: str = Query("", max_length=10), page: Page = 1, ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(VIEW_CUSTOMERS))
):
    return respond(request, await customers_admin.list_guest_orders(ctx, q, status, payment, page))


@router.get("/guest-orders/export")
async def export_guest_orders(q: str = Q, status: str = Query("", max_length=20), payment: str = Query("", max_length=10), ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(VIEW_CUSTOMERS))):
    text, n = await customers_admin.export_guest_orders(ctx, q, status, payment)
    audit.record(ctx, staff.id, "guest_orders.export", None, {"rows": n})
    await ctx.session.commit()
    return _csv(text, f"curry-crafted-guest-orders-{_day()}.csv")


@router.get("/guest-orders/{order_id}")
async def guest_order(request: Request, order_id: Id, ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(VIEW_CUSTOMERS))):
    return respond(request, {"order": await customers_admin.guest_order_detail(ctx, order_id)})


# ---------------------------------------------------------------------- loyalty


@router.get("/loyalty")
async def loyalty(request: Request, ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(MANAGE_LOYALTY))):
    return respond(request, await loyalty_admin.overview(ctx))


@router.put("/loyalty/config")
async def loyalty_config(request: Request, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_LOYALTY)), body: dict[str, Any] = Depends(json_body)):
    rules = await loyalty_admin.save_rules(ctx, staff, body)
    await ctx.session.commit()
    return respond(request, {"rules": rules})


@router.get("/loyalty/transactions")
async def loyalty_transactions(request: Request, q: str = Q, kind: str = Query("", max_length=12), page: Page = 1, ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(MANAGE_LOYALTY))):
    return respond(request, await loyalty_admin.ledger(ctx, q, kind, page))


@router.get("/loyalty/transactions/export")
async def export_transactions(q: str = Q, kind: str = Query("", max_length=12), ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_LOYALTY))):
    text, n = await loyalty_admin.export_ledger(ctx, q, kind)
    audit.record(ctx, staff.id, "loyalty.export", None, {"rows": n})
    await ctx.session.commit()
    return _csv(text, f"curry-crafted-loyalty-{_day()}.csv")


@router.post("/loyalty/adjustments")
async def loyalty_adjust(request: Request, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(ADJUST_LOYALTY)), body: dict[str, Any] = Depends(json_body)):
    result = await loyalty_admin.adjust(ctx, staff, body)
    await ctx.session.commit()
    return respond(request, result)


# ---------------------------------------------------------------------- referrals


@router.get("/referrals")
async def referrals(request: Request, q: str = Q, page: Page = 1, ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(MANAGE_LOYALTY))):
    return respond(request, await loyalty_admin.referrals(ctx, q, page))


@router.get("/referrals/export")
async def export_referrals(ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_LOYALTY))):
    text, n = await loyalty_admin.export_referrals(ctx)
    audit.record(ctx, staff.id, "referrals.export", None, {"rows": n})
    await ctx.session.commit()
    return _csv(text, f"curry-crafted-referrals-{_day()}.csv")
