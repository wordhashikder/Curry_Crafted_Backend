"""Admin Marketing and Website API: promotions, newsletter and FAQs.

    GET  /admin/promotions?q=&status=&page=          promo codes with usage and status           manage_marketing
    POST /admin/promotions                           new code
    GET  /admin/promotions/{code}                    one code with its redemptions
    PUT  /admin/promotions/{code}                    change rules (the code itself never changes)
    PUT  /admin/promotions/{code}/active             {"active": bool}  (expired codes stay off)
    GET  /admin/newsletter?q=&status=&page=          subscribers with consent record (+ /export)
    PUT  /admin/newsletter/{id}/status               {"status": "unsubscribed"}
    GET  /admin/faqs?q=&status=&category=&page=      FAQ items                                    manage_faqs
    POST /admin/faqs  PUT /admin/faqs/{id}  DELETE /admin/faqs/{id}  PUT /admin/faqs/{id}/active  PUT /admin/faqs/{id}/move

Every change is audit-logged. Changes need a JSON body (CSRF protection, see deps.json_body).
"""

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import Response

from app.api.deps import get_ctx, json_body, require_staff
from app.core.context import Ctx
from app.core.http import respond
from app.core.permissions import MANAGE_FAQS, MANAGE_MARKETING
from app.models import Staff
from app.services import audit, faqs, newsletter_admin, promotions

router = APIRouter(prefix="/admin")
Id = Annotated[int, Path(ge=1, le=2_147_483_647)]
Code = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{3,40}$")]
Page = Annotated[int, Query(ge=1, le=100_000)]
Q = Query("", max_length=80)


# ---------------------------------------------------------------------- promotions


@router.get("/promotions")
async def list_promotions(request: Request, q: str = Q, status: str = Query("", max_length=12), page: Page = 1, ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(MANAGE_MARKETING))):
    return respond(request, await promotions.list_admin(ctx, q, status, page))


@router.post("/promotions")
async def create_promotion(request: Request, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_MARKETING)), body: dict[str, Any] = Depends(json_body)):
    promo = await promotions.create(ctx, staff, body)
    await ctx.session.commit()
    return respond(request, {"promotion": promo})


@router.get("/promotions/{code}")
async def get_promotion(request: Request, code: Code, ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(MANAGE_MARKETING))):
    return respond(request, await promotions.detail(ctx, code))


@router.put("/promotions/{code}")
async def update_promotion(request: Request, code: Code, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_MARKETING)), body: dict[str, Any] = Depends(json_body)):
    promo = await promotions.update(ctx, staff, code, body)
    await ctx.session.commit()
    return respond(request, {"promotion": promo})


@router.put("/promotions/{code}/active")
async def promotion_active(request: Request, code: Code, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_MARKETING)), body: dict[str, Any] = Depends(json_body)):
    promo = await promotions.set_active(ctx, staff, code, body.get("active"))
    await ctx.session.commit()
    return respond(request, {"promotion": promo})


# ---------------------------------------------------------------------- newsletter


@router.get("/newsletter")
async def list_newsletter(request: Request, q: str = Q, status: str = Query("", max_length=14), page: Page = 1, ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(MANAGE_MARKETING))):
    return respond(request, await newsletter_admin.list_page(ctx, q, status, page))


@router.get("/newsletter/export")
async def export_newsletter(q: str = Q, status: str = Query("", max_length=14), ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_MARKETING))):
    text, n = await newsletter_admin.export_csv(ctx, q, status)
    audit.record(ctx, staff.id, "newsletter.export", None, {"rows": n})
    await ctx.session.commit()
    return Response(text, media_type="text/csv; charset=utf-8", headers={"content-disposition": f'attachment; filename="curry-crafted-newsletter-{date.today().isoformat()}.csv"', "cache-control": "no-store"})


@router.put("/newsletter/{sub_id}/status")
async def newsletter_status(request: Request, sub_id: Id, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_MARKETING)), body: dict[str, Any] = Depends(json_body)):
    sub = await newsletter_admin.set_status(ctx, staff, sub_id, body.get("status"))
    await ctx.session.commit()
    return respond(request, {"subscriber": sub})


# ---------------------------------------------------------------------- FAQs


@router.get("/faqs")
async def list_faqs(
    request: Request, q: str = Q, status: str = Query("", max_length=12), category: str = Query("", max_length=60), page: Page = 1, ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(MANAGE_FAQS))
):
    return respond(request, await faqs.list_admin(ctx, q, status, category, page))


@router.post("/faqs")
async def create_faq(request: Request, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_FAQS)), body: dict[str, Any] = Depends(json_body)):
    faq = await faqs.create(ctx, staff, body)
    await ctx.session.commit()
    return respond(request, {"faq": faq})


@router.put("/faqs/{faq_id}")
async def update_faq(request: Request, faq_id: Id, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_FAQS)), body: dict[str, Any] = Depends(json_body)):
    faq = await faqs.update(ctx, staff, faq_id, body)
    await ctx.session.commit()
    return respond(request, {"faq": faq})


@router.put("/faqs/{faq_id}/active")
async def faq_active(request: Request, faq_id: Id, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_FAQS)), body: dict[str, Any] = Depends(json_body)):
    faq = await faqs.set_active(ctx, staff, faq_id, body.get("active"))
    await ctx.session.commit()
    return respond(request, {"faq": faq})


@router.put("/faqs/{faq_id}/move")
async def faq_move(request: Request, faq_id: Id, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_FAQS)), body: dict[str, Any] = Depends(json_body)):
    faq = await faqs.move(ctx, staff, faq_id, body.get("direction"))
    await ctx.session.commit()
    return respond(request, {"faq": faq})


@router.delete("/faqs/{faq_id}")
async def delete_faq(request: Request, faq_id: Id, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_FAQS)), _body: dict[str, Any] = Depends(json_body)):
    await faqs.delete(ctx, staff, faq_id)
    await ctx.session.commit()
    return respond(request, {"deleted": True})
