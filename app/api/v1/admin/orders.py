"""Admin Orders & Fulfilment API.

    GET  /admin/orders?q=&status=&payment=&fulfilment=&date=&page=   orders (newest first)
    GET  /admin/orders/export                                         CSV of the same filter
    GET  /admin/orders/{id}                                           one order in full
    PUT  /admin/orders/{id}/advance                                   next workflow step
    PUT  /admin/orders/{id}/status                                    {"status": next step | "cancelled", "note"}
    PUT  /admin/orders/{id}/packing                                   {"packing": awaiting | in_progress | packed}

    GET  /admin/group-orders?q=&status=&page=   (+ /export, /{id})    read-only

    GET  /admin/production?date=        PUT /admin/production/status {date, status}      GET /admin/production/export?date=
    GET  /admin/packing?date=           PUT /admin/packing/start {date, group}
    GET  /admin/delivery/operations?date=            GET /admin/delivery/operations/export?date=
    GET  /admin/delivery/postcodes      POST /admin/delivery/postcodes      PUT /admin/delivery/postcodes/{prefix}/active

Capability manage_orders (Super Admin, Operations Manager, Order Manager); postcode coverage needs manage_settings.
Every change is audit-logged. Changes need a JSON body (CSRF protection, see deps.json_body).
"""

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import Response

from app.api.deps import get_ctx, json_body, require_staff
from app.core.context import Ctx
from app.core.http import ApiError, respond
from app.core.permissions import MANAGE_ORDERS, MANAGE_SETTINGS
from app.models import Staff
from app.services import audit, fulfilment, group_orders_admin, orders_admin

router = APIRouter(prefix="/admin")

Id = Annotated[int, Path(ge=1, le=2_147_483_647)]
Day = Query("", max_length=10)


def _csv(text: str, name: str) -> Response:
    return Response(text, media_type="text/csv; charset=utf-8", headers={"content-disposition": f'attachment; filename="{name}"', "cache-control": "no-store"})


# ---------------------------------------------------------------------- orders


@router.get("/orders")
async def list_orders(
    request: Request,
    q: str = Query("", max_length=80),
    status: str = Query("", max_length=20),
    payment: str = Query("", max_length=10),
    fulfilment_: str = Query("", alias="fulfilment", max_length=12),
    when: str = Query("", alias="date", max_length=10),
    page: int = Query(1, ge=1, le=100_000),
    ctx: Ctx = Depends(get_ctx),
    _s: Staff = Depends(require_staff(MANAGE_ORDERS)),
):
    return respond(request, await orders_admin.list_page(ctx, q, status, payment, fulfilment_, when, page))


# Declared before "/orders/{id}" so "export" is never read as an id.
@router.get("/orders/export")
async def export_orders(
    q: str = Query("", max_length=80),
    status: str = Query("", max_length=20),
    payment: str = Query("", max_length=10),
    fulfilment_: str = Query("", alias="fulfilment", max_length=12),
    when: str = Query("", alias="date", max_length=10),
    ctx: Ctx = Depends(get_ctx),
    staff: Staff = Depends(require_staff(MANAGE_ORDERS)),
):
    text, n = await orders_admin.export_csv(ctx, q, status, payment, fulfilment_, when)
    audit.record(ctx, staff.id, "orders.export", None, {"rows": n})
    await ctx.session.commit()
    return _csv(text, f"curry-crafted-orders-{date.today().isoformat()}.csv")


@router.get("/orders/{order_id}")
async def get_order(request: Request, order_id: Id, ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(MANAGE_ORDERS))):
    return respond(request, {"order": await orders_admin.detail(ctx, order_id)})


@router.put("/orders/{order_id}/advance")
async def advance_order(
    request: Request, order_id: Id, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_ORDERS)), _body: dict[str, Any] = Depends(json_body)
):
    await orders_admin.advance(ctx, staff, order_id)
    await ctx.session.commit()
    return respond(request, {"order": await orders_admin.detail(ctx, order_id)})


@router.put("/orders/{order_id}/status")
async def set_order_status(
    request: Request, order_id: Id, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_ORDERS)), body: dict[str, Any] = Depends(json_body)
):
    status, note = body.get("status"), body.get("note", "")
    if not isinstance(status, str) or not isinstance(note, str):
        raise ApiError("Invalid value.", 422)
    await orders_admin.set_status(ctx, staff, order_id, status, note.strip())
    await ctx.session.commit()
    return respond(request, {"order": await orders_admin.detail(ctx, order_id)})


@router.put("/orders/{order_id}/packing")
async def set_order_packing(
    request: Request, order_id: Id, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_ORDERS)), body: dict[str, Any] = Depends(json_body)
):
    value = body.get("packing")
    await orders_admin.set_packing(ctx, staff, order_id, value if isinstance(value, str) else "")
    await ctx.session.commit()
    return respond(request, {"order": await orders_admin.detail(ctx, order_id)})


# ---------------------------------------------------------------- group orders


@router.get("/group-orders")
async def list_group_orders(
    request: Request,
    q: str = Query("", max_length=80),
    status: str = Query("", max_length=12),
    page: int = Query(1, ge=1, le=100_000),
    ctx: Ctx = Depends(get_ctx),
    _s: Staff = Depends(require_staff(MANAGE_ORDERS)),
):
    return respond(request, await group_orders_admin.list_page(ctx, q, status, page))


@router.get("/group-orders/export")
async def export_group_orders(
    q: str = Query("", max_length=80), status: str = Query("", max_length=12), ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_ORDERS))
):
    text, n = await group_orders_admin.export_csv(ctx, q, status)
    audit.record(ctx, staff.id, "group_orders.export", None, {"rows": n})
    await ctx.session.commit()
    return _csv(text, f"curry-crafted-group-orders-{date.today().isoformat()}.csv")


@router.get("/group-orders/{group_id}")
async def get_group_order(request: Request, group_id: Id, ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(MANAGE_ORDERS))):
    g = await group_orders_admin.detail(ctx, group_id)
    if not g:
        raise ApiError("That group order no longer exists.", 404)
    return respond(request, {"group": g})


# ------------------------------------------------------------------ production


@router.get("/production")
async def get_production(request: Request, day: str = Query("", alias="date", max_length=10), ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(MANAGE_ORDERS))):
    return respond(request, await fulfilment.production(ctx, day))


@router.get("/production/export")
async def export_production(day: str = Query("", alias="date", max_length=10), ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_ORDERS))):
    text, n, d = await fulfilment.production_csv(ctx, day)
    audit.record(ctx, staff.id, "production.export", d, {"rows": n})
    await ctx.session.commit()
    return _csv(text, f"curry-crafted-production-{d}.csv")


@router.put("/production/status")
async def set_production_status(request: Request, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_ORDERS)), body: dict[str, Any] = Depends(json_body)):
    day, status = body.get("date"), body.get("status")
    out = await fulfilment.set_production_status(ctx, staff, day if isinstance(day, str) else "", status if isinstance(status, str) else "")
    await ctx.session.commit()
    return respond(request, out)


# --------------------------------------------------------------------- packing


@router.get("/packing")
async def get_packing(request: Request, day: str = Query("", alias="date", max_length=10), ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(MANAGE_ORDERS))):
    return respond(request, await fulfilment.packing(ctx, day))


@router.put("/packing/start")
async def start_packing(request: Request, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_ORDERS)), body: dict[str, Any] = Depends(json_body)):
    day, group = body.get("date"), body.get("group")
    out = await fulfilment.start_packing(ctx, staff, day if isinstance(day, str) else "", group if isinstance(group, str) else "")
    await ctx.session.commit()
    return respond(request, out)


# -------------------------------------------------------------------- delivery


@router.get("/delivery/operations")
async def get_delivery_operations(
    request: Request, day: str = Query("", alias="date", max_length=10), ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(MANAGE_ORDERS))
):
    return respond(request, await fulfilment.delivery_ops(ctx, day))


@router.get("/delivery/operations/export")
async def export_delivery(day: str = Query("", alias="date", max_length=10), ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_ORDERS))):
    text, n, d = await fulfilment.delivery_csv(ctx, day)
    audit.record(ctx, staff.id, "delivery.export", d, {"rows": n})
    await ctx.session.commit()
    return _csv(text, f"curry-crafted-delivery-list-{d}.csv")


@router.get("/delivery/postcodes")
async def get_postcodes(request: Request, ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(MANAGE_ORDERS))):
    return respond(request, await fulfilment.postcodes(ctx))


@router.post("/delivery/postcodes")
async def add_postcode(request: Request, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_SETTINGS)), body: dict[str, Any] = Depends(json_body)):
    row = await fulfilment.add_postcode(ctx, staff, body)
    await ctx.session.commit()
    return respond(request, {"postcode": row}, 201)


@router.put("/delivery/postcodes/{prefix}/active")
async def set_postcode_active(
    request: Request,
    prefix: str = Path(pattern=r"^[A-Za-z]{1,2}[0-9]{0,2}[A-Za-z]?$", max_length=5),
    ctx: Ctx = Depends(get_ctx),
    staff: Staff = Depends(require_staff(MANAGE_SETTINGS)),
    body: dict[str, Any] = Depends(json_body),
):
    active = body.get("active")
    if not isinstance(active, bool):
        raise ApiError("Invalid value.", 422)
    row = await fulfilment.set_postcode_active(ctx, staff, prefix, active)
    await ctx.session.commit()
    return respond(request, {"postcode": row})
