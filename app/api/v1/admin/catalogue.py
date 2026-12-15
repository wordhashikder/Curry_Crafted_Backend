"""Admin Catalogue API: Categories, Bundles, Meal Plans and Subscriptions.

    GET    /admin/categories?q=                 list with product counts
    POST   /admin/categories                    create
    PUT    /admin/categories/{id}               rename / re-describe / re-order
    PUT    /admin/categories/{id}/active        show or hide for new products
    DELETE /admin/categories/{id}               only while no product uses it

    GET    /admin/bundles                       list (+ dishes to choose from)
    POST   /admin/bundles                       create (starts switched off)
    PUT    /admin/bundles/{id}                  edit price, contents and steps
    PUT    /admin/bundles/{id}/active           switch on / off (a bundle with no price can't be switched on)

    GET    /admin/meal-plans                    plan offerings
    POST   /admin/meal-plans                    create (starts switched off)
    PUT    /admin/meal-plans/{id}               edit
    PUT    /admin/meal-plans/{id}/active        switch on / off

    GET    /admin/subscriptions?q=&status=&page=     customers' plans
    GET    /admin/subscriptions/export               CSV of the same filter
    PUT    /admin/subscriptions/{id}/action          pause | resume | skip | cancel

Capabilities: manage_catalogue (Super Admin, Product Manager), manage_subscriptions (Super Admin, Operations Manager,
Order Manager). Every change is audit-logged. Changes need a JSON body (CSRF protection, see deps.json_body).
"""

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import Response

from app.api.deps import get_ctx, json_body, require_staff
from app.core.context import Ctx
from app.core.http import ApiError, respond
from app.core.permissions import MANAGE_CATALOGUE, MANAGE_SUBSCRIPTIONS
from app.models import Staff
from app.services import audit, bundles_admin, categories_admin, meal_plans_admin, subscriptions_admin

router = APIRouter(prefix="/admin")

Id = Annotated[int, Path(ge=1, le=2_147_483_647)]


def _active(body: dict[str, Any]) -> bool:
    value = body.get("active")
    if not isinstance(value, bool):
        raise ApiError("Invalid value.", 422)
    return value


# ------------------------------------------------------------------ categories


@router.get("/categories")
async def list_categories(request: Request, q: str = Query("", max_length=80), ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(MANAGE_CATALOGUE))):
    return respond(request, await categories_admin.list_all(ctx, q))


@router.post("/categories")
async def create_category(request: Request, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_CATALOGUE)), body: dict[str, Any] = Depends(json_body)):
    c = await categories_admin.create(ctx, staff, body)
    await ctx.session.commit()
    return respond(request, {"category": categories_admin.dto(c, await categories_admin.product_counts(ctx.session))}, 201)


@router.put("/categories/{category_id}")
async def update_category(
    request: Request, category_id: Id, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_CATALOGUE)), body: dict[str, Any] = Depends(json_body)
):
    c = await categories_admin.update(ctx, staff, category_id, body)
    await ctx.session.commit()
    return respond(request, {"category": categories_admin.dto(c, await categories_admin.product_counts(ctx.session))})


@router.put("/categories/{category_id}/active")
async def set_category_active(
    request: Request, category_id: Id, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_CATALOGUE)), body: dict[str, Any] = Depends(json_body)
):
    c = await categories_admin.set_active(ctx, staff, category_id, _active(body))
    await ctx.session.commit()
    return respond(request, {"category": categories_admin.dto(c, await categories_admin.product_counts(ctx.session))})


@router.delete("/categories/{category_id}")
async def delete_category(
    request: Request, category_id: Id, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_CATALOGUE)), _body: dict[str, Any] = Depends(json_body)
):
    gone = await categories_admin.delete(ctx, staff, category_id)
    await ctx.session.commit()
    return respond(request, {"deleted": gone})


# --------------------------------------------------------------------- bundles


@router.get("/bundles")
async def list_bundles(request: Request, ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(MANAGE_CATALOGUE))):
    return respond(request, await bundles_admin.list_all(ctx))


async def _bundle_out(ctx: Ctx, b) -> dict[str, Any]:
    names = {p.slug: p.name for p in (await bundles_admin.product_index(ctx.session)).values()}
    return {"bundle": bundles_admin.dto(b, names, ctx.frozen_enabled)}


@router.post("/bundles")
async def create_bundle(request: Request, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_CATALOGUE)), body: dict[str, Any] = Depends(json_body)):
    b = await bundles_admin.create(ctx, staff, body)
    await ctx.session.commit()
    return respond(request, await _bundle_out(ctx, b), 201)


@router.put("/bundles/{bundle_id}")
async def update_bundle(
    request: Request, bundle_id: Id, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_CATALOGUE)), body: dict[str, Any] = Depends(json_body)
):
    b = await bundles_admin.update(ctx, staff, bundle_id, body)
    await ctx.session.commit()
    return respond(request, await _bundle_out(ctx, b))


@router.put("/bundles/{bundle_id}/active")
async def set_bundle_active(
    request: Request, bundle_id: Id, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_CATALOGUE)), body: dict[str, Any] = Depends(json_body)
):
    b = await bundles_admin.set_active(ctx, staff, bundle_id, _active(body))
    await ctx.session.commit()
    return respond(request, await _bundle_out(ctx, b))


# ------------------------------------------------------------------- meal plans


@router.get("/meal-plans")
async def list_meal_plans(request: Request, ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(MANAGE_CATALOGUE))):
    return respond(request, await meal_plans_admin.list_all(ctx))


async def _plan_out(ctx: Ctx, o) -> dict[str, Any]:
    from sqlalchemy import select

    from app.models import Bundle

    bundles = {b.id: b for b in (await ctx.session.scalars(select(Bundle))).all()}
    return {"plan": meal_plans_admin.dto(o, bundles)}


@router.post("/meal-plans")
async def create_meal_plan(request: Request, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_CATALOGUE)), body: dict[str, Any] = Depends(json_body)):
    o = await meal_plans_admin.create(ctx, staff, body)
    await ctx.session.commit()
    return respond(request, await _plan_out(ctx, o), 201)


@router.put("/meal-plans/{plan_id}")
async def update_meal_plan(
    request: Request, plan_id: Id, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_CATALOGUE)), body: dict[str, Any] = Depends(json_body)
):
    o = await meal_plans_admin.update(ctx, staff, plan_id, body)
    await ctx.session.commit()
    return respond(request, await _plan_out(ctx, o))


@router.put("/meal-plans/{plan_id}/active")
async def set_meal_plan_active(
    request: Request, plan_id: Id, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_CATALOGUE)), body: dict[str, Any] = Depends(json_body)
):
    o = await meal_plans_admin.set_active(ctx, staff, plan_id, _active(body))
    await ctx.session.commit()
    return respond(request, await _plan_out(ctx, o))


# ---------------------------------------------------------------- subscriptions


@router.get("/subscriptions")
async def list_subscriptions(
    request: Request,
    q: str = Query("", max_length=80),
    status: str = Query("", max_length=12),
    page: int = Query(1, ge=1, le=100_000),
    ctx: Ctx = Depends(get_ctx),
    _s: Staff = Depends(require_staff(MANAGE_SUBSCRIPTIONS)),
):
    return respond(request, await subscriptions_admin.list_page(ctx, q, status, page))


# Declared before "/{id}/action" so "export" is never read as an id.
@router.get("/subscriptions/export")
async def export_subscriptions(
    q: str = Query("", max_length=80),
    status: str = Query("", max_length=12),
    ctx: Ctx = Depends(get_ctx),
    staff: Staff = Depends(require_staff(MANAGE_SUBSCRIPTIONS)),
):
    text, n = await subscriptions_admin.export_csv(ctx, q, status)
    audit.record(ctx, staff.id, "subscriptions.export", None, {"rows": n})
    await ctx.session.commit()
    return Response(
        text,
        media_type="text/csv; charset=utf-8",
        headers={"content-disposition": f'attachment; filename="curry-crafted-subscriptions-{date.today().isoformat()}.csv"', "cache-control": "no-store"},
    )


@router.put("/subscriptions/{plan_id}/action")
async def subscription_action(
    request: Request, plan_id: Id, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_SUBSCRIPTIONS)), body: dict[str, Any] = Depends(json_body)
):
    action = body.get("action")
    out = await subscriptions_admin.act(ctx, staff, plan_id, action if isinstance(action, str) else "")
    await ctx.session.commit()
    return respond(request, {"subscription": out})
