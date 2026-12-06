"""Checkout, demo payment, order confirmation and reorder."""

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, Path, Request

from app.api.deps import get_ctx, json_body
from app.core.context import Ctx
from app.core.http import ApiError, respond
from app.models import Order
from app.services import orders as order_service
from app.services.customers import POSTCODE_COOKIE, current_customer, postcode_cookie, remember_order, remembered_orders
from app.utils.coerce import text

router = APIRouter()
REFERENCE = Path(pattern=r"^[A-Za-z0-9-]+$")


async def may_view(ctx: Ctx, order: Order) -> bool:
    customer = await current_customer(ctx)
    return bool(customer and order.customer_id == customer.id) or order.reference in remembered_orders(ctx)


@router.post("/checkout")
async def checkout(request: Request, ctx: Ctx = Depends(get_ctx), body: dict[str, Any] = Depends(json_body)):
    result = await order_service.create_order(ctx, body, await current_customer(ctx))
    await ctx.session.commit()
    postcode = result.pop("postcode")
    cookies = [remember_order(ctx, result["reference"])]
    # Collection orders have no delivery postcode, so the visitor's saved delivery postcode is left alone.
    if postcode:
        cookies.append(postcode_cookie(postcode))
    return respond(request, result, cookies=cookies)


@router.post("/checkout/pay")
async def pay(request: Request, ctx: Ctx = Depends(get_ctx), body: dict[str, Any] = Depends(json_body)):
    order = await order_service.find_order(ctx, text(body.get("reference"), 20), for_update=True)
    if not order or not await may_view(ctx, order):
        raise ApiError("We couldn't find that order.", 404)
    if order.payment_status == "paid":
        return respond(request, {"status": "paid", "reference": order.reference})  # repeat submission: no second payment
    checked = order_service.validate_demo_card(body, ctx.now)
    if "fields" in checked:
        raise ApiError("Please check your card details.", 422, {"fields": checked["fields"]})
    await asyncio.sleep(0.7)  # a moment of "processing" so the payment step feels real
    status, data = await order_service.settle_demo_payment(ctx, order, checked["card"])
    await ctx.session.commit()
    return respond(request, data, status)


@router.get("/orders/{reference}")
async def get_order(request: Request, reference: str = REFERENCE, ctx: Ctx = Depends(get_ctx)):
    order = await order_service.find_order(ctx, reference)
    if not order:
        raise ApiError("We couldn't find that order.", 404)
    if not await may_view(ctx, order):
        raise ApiError("Sign in to view this order.", 403, {"reference": order.reference})
    items = await order_service.items_of(ctx, [order.id])
    return respond(request, {"order": order_service.order_dto(order), "items": [order_service.item_dto(i) for i in items[order.id]]})


@router.post("/orders/{reference}/reorder")
async def reorder(request: Request, reference: str = REFERENCE, ctx: Ctx = Depends(get_ctx), _body: dict[str, Any] = Depends(json_body)):
    customer = await current_customer(ctx)
    if not customer:
        raise ApiError("Please sign in.", 401)
    order = await order_service.find_order(ctx, reference)
    if not order or order.customer_id != customer.id:
        raise ApiError("We couldn't find that order.", 404)
    return respond(request, await order_service.reorder_check(ctx, order, ctx.cookies.get(POSTCODE_COOKIE)))
