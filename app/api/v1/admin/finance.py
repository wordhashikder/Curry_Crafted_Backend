"""Admin Finance API: Stripe payments and refunds (reports live in reports.py).

    GET  /admin/payments?q=&status=&page=      Stripe payment records (view_payments)
    GET  /admin/payments/export                CSV of the same filter
    GET  /admin/refunds?q=&page=               refunds, newest first (manage_refunds)
    GET  /admin/refunds/export                 CSV
    GET  /admin/refunds/orders?q=              paid Stripe orders with money left to refund
    POST /admin/refunds                        {orderId, amountPence?, reason}: sends money back through Stripe

Every refund is permission-controlled and audit-logged. Changes need a JSON body (CSRF protection, see deps.json_body).
"""

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response

from app.api.deps import get_ctx, json_body, require_staff
from app.core.context import Ctx
from app.core.http import respond
from app.core.permissions import MANAGE_REFUNDS, VIEW_PAYMENTS
from app.models import Staff
from app.services import audit, payments

router = APIRouter(prefix="/admin")
Page = Annotated[int, Query(ge=1, le=100_000)]


def _csv(text: str, name: str) -> Response:
    return Response(text, media_type="text/csv; charset=utf-8", headers={"content-disposition": f'attachment; filename="{name}"', "cache-control": "no-store"})


@router.get("/payments")
async def list_payments(
    request: Request, q: str = Query("", max_length=80), status: str = Query("", max_length=12), page: Page = 1, ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(VIEW_PAYMENTS))
):
    data = await payments.list_payments(ctx, q, status, page)
    await ctx.session.commit()  # the page may have settled stale Checkout sessions
    return respond(request, data)


@router.get("/payments/export")
async def export_payments(q: str = Query("", max_length=80), status: str = Query("", max_length=12), ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(VIEW_PAYMENTS))):
    text, n = await payments.export_payments(ctx, q, status)
    audit.record(ctx, staff.id, "payments.export", None, {"rows": n})
    await ctx.session.commit()
    return _csv(text, f"curry-crafted-payments-{date.today().isoformat()}.csv")


@router.get("/refunds")
async def list_refunds(request: Request, q: str = Query("", max_length=80), page: Page = 1, ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(MANAGE_REFUNDS))):
    return respond(request, await payments.list_refunds(ctx, q, page))


# Static paths first so "export" and "orders" are never read as ids.
@router.get("/refunds/export")
async def export_refunds(ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_REFUNDS))):
    text, n = await payments.export_refunds(ctx)
    audit.record(ctx, staff.id, "refunds.export", None, {"rows": n})
    await ctx.session.commit()
    return _csv(text, f"curry-crafted-refunds-{date.today().isoformat()}.csv")


@router.get("/refunds/orders")
async def refundable(request: Request, q: str = Query("", max_length=80), ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(MANAGE_REFUNDS))):
    return respond(request, {"orders": await payments.refundable_orders(ctx, q)})


@router.post("/refunds")
async def create_refund(request: Request, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_REFUNDS)), body: dict[str, Any] = Depends(json_body)):
    order_id = body.get("orderId")
    if isinstance(order_id, bool) or not isinstance(order_id, int):
        from app.core.http import invalid_fields

        raise invalid_fields({"orderId": "Choose an order to refund."})
    refund = await payments.refund_order(ctx, staff, order_id, body.get("amountPence"), body.get("reason"))
    await ctx.session.commit()
    return respond(request, {"refund": refund})
