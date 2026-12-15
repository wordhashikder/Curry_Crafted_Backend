"""Public storefront endpoints: catalogue, settings, delivery, basket quote, search, schedule and forms."""

from typing import Any

from fastapi import APIRouter, Depends, Path, Request
from sqlalchemy import text as sql_text

from app.api.deps import get_ctx, json_body
from app.core.context import Ctx
from app.core.http import ApiError, respond
from app.services import faqs as faqs_service
from app.services import forms, stripe_client
from app.services import reviews as reviews_service
from app.services.catalog import check_postcode, frozen_restrictions, get_bundles, get_products, search_products
from app.services.customers import POSTCODE_COOKIE, current_customer, customer_dto, postcode_cookie
from app.services.pricing import build_quote
from app.services.schedule import get_schedule
from app.utils.coerce import text, whole

router = APIRouter()


@router.get("/health")
async def health(request: Request, ctx: Ctx = Depends(get_ctx)):
    await ctx.session.execute(sql_text("SELECT 1"))
    return respond(request, {"ok": True, "service": "curry-crafted-api", "database": "ok"})


@router.get("/session")
async def session(request: Request, ctx: Ctx = Depends(get_ctx)):
    saved = ctx.cookies.get(POSTCODE_COOKIE)
    checked = await check_postcode(ctx, saved) if saved else None
    customer = await current_customer(ctx)
    return respond(request, {"user": customer_dto(customer) if customer else None, "postcode": checked["result"] if checked and checked["valid"] else None})


@router.get("/config")
async def config(request: Request, ctx: Ctx = Depends(get_ctx)):
    return respond(request, {"config": ctx.config, "stripeEnabled": stripe_client.enabled(), "settings": ctx.settings.dto()})


@router.get("/faqs")
async def faqs(request: Request, ctx: Ctx = Depends(get_ctx)):
    """Active FAQ items written in the dashboard, in display order."""
    return respond(request, {"faqs": await faqs_service.public(ctx)})


@router.get("/settings")
async def settings(request: Request, ctx: Ctx = Depends(get_ctx)):
    return respond(request, {"settings": ctx.settings.dto()})


@router.get("/reviews")
async def reviews(request: Request, ctx: Ctx = Depends(get_ctx)):
    """Approved customer reviews for the website. Empty while the homepage reviews switch is off."""
    return respond(request, await reviews_service.public_feed(ctx))


@router.get("/catalog/products")
async def products(request: Request, ctx: Ctx = Depends(get_ctx)):
    return respond(request, {"products": await get_products(ctx)})


@router.get("/catalog/bundles")
async def bundles(request: Request, ctx: Ctx = Depends(get_ctx)):
    return respond(request, {"bundles": await get_bundles(ctx)})


@router.get("/delivery/restrictions")
async def restrictions(request: Request, ctx: Ctx = Depends(get_ctx)):
    # Frozen courier restrictions only apply while the Frozen range is live.
    return respond(request, {"restrictions": await frozen_restrictions(ctx) if ctx.frozen_enabled else []})


@router.post("/postcode")
async def set_postcode(request: Request, ctx: Ctx = Depends(get_ctx), body: dict[str, Any] = Depends(json_body)):
    checked = await check_postcode(ctx, text(body.get("postcode"), 12))
    if not checked["valid"]:
        raise ApiError(checked["error"], 422)
    return respond(request, {"result": checked["result"]}, cookies=[postcode_cookie(checked["result"]["postcode"])])


@router.delete("/postcode")
async def clear_postcode(request: Request):
    return respond(request, {"cleared": True}, cookies=[postcode_cookie(None)])


@router.post("/cart/quote")
async def quote(request: Request, ctx: Ctx = Depends(get_ctx), body: dict[str, Any] = Depends(json_body)):
    customer = await current_customer(ctx)
    redeem = whole(body.get("redeemPoints"))
    q = await build_quote(
        ctx,
        lines=body.get("lines"),
        postcode=text(body.get("postcode"), 12) or None,
        promo_code=text(body.get("promoCode"), 40) or None,
        redeem_points=redeem if redeem is not None else 0,
        customer_id=customer.id if customer else None,
        fulfilment=body.get("fulfilment"),
    )
    return respond(request, {"quote": q})


@router.get("/search")
async def search(request: Request, q: str = "", ctx: Ctx = Depends(get_ctx)):
    query = q.strip()[:60]
    all_products = await get_products(ctx)
    matches = search_products(all_products, query) if query else [p for p in all_products if p["featured"]]
    results = [{k: p[k] for k in ("slug", "name", "image", "range", "category", "pricePence", "available")} for p in matches[:6]]
    return respond(request, {"query": query, "total": len(matches), "results": results})


@router.get("/schedule")
async def schedule(request: Request, ctx: Ctx = Depends(get_ctx)):
    return respond(request, {"schedule": await get_schedule(ctx)})


@router.post("/forms/{kind}")
async def submit_form(request: Request, kind: str = Path(pattern=r"^[a-z]+$"), ctx: Ctx = Depends(get_ctx), body: dict[str, Any] = Depends(json_body)):
    data = await forms.submit(ctx, kind, body)
    await ctx.session.commit()
    return respond(request, data)
