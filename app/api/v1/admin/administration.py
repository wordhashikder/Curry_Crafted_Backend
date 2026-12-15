"""Admin Administration and Reports API: staff & roles, business settings, reports.

    GET  /admin/staff                          staff, roles and the permission matrix           manage_staff
    POST /admin/staff                          new account (invite email, or temporary password)
    PUT  /admin/staff/{id}/role                {"role"}
    PUT  /admin/staff/{id}/active              {"active": bool}
    POST /admin/staff/{id}/invite              send a fresh invitation link
    GET  /admin/business-settings              every tab, never any secret                      manage_settings
    PUT  /admin/business-settings/{general|collection|commercial}
    GET  /admin/reports/{sales|products|operations}?days=     (+ /export)   view_*_reports (one per section)

Every change is audit-logged. Changes need a JSON body (CSRF protection, see deps.json_body).
"""

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import Response

from app.api.deps import get_ctx, json_body, require_staff
from app.core.context import Ctx
from app.core.http import respond
from app.core.permissions import MANAGE_SETTINGS, MANAGE_STAFF, VIEW_OPERATIONAL_REPORTS, VIEW_PRODUCT_REPORTS, VIEW_SALES_REPORTS
from app.models import Staff
from app.services import audit, business_settings, mailer, reports, staff_admin
from app.services.identity import send_all

router = APIRouter(prefix="/admin")
Id = Annotated[int, Path(ge=1, le=2_147_483_647)]
Days = Annotated[int, Query(ge=1, le=365)]


def _csv(text: str, name: str) -> Response:
    return Response(text, media_type="text/csv; charset=utf-8", headers={"content-disposition": f'attachment; filename="{name}"', "cache-control": "no-store"})


# ---------------------------------------------------------------------- staff & roles


@router.get("/staff")
async def staff_list(request: Request, ctx: Ctx = Depends(get_ctx), me: Staff = Depends(require_staff(MANAGE_STAFF))):
    return respond(request, await staff_admin.overview(ctx, me))


@router.post("/staff")
async def staff_create(request: Request, ctx: Ctx = Depends(get_ctx), me: Staff = Depends(require_staff(MANAGE_STAFF)), body: dict[str, Any] = Depends(json_body)):
    created, email = await staff_admin.create(ctx, me, body)
    await ctx.session.commit()
    sent = False
    if email:
        await send_all([email])
        sent = mailer.configured()
    return respond(request, {"staff": created, "invited": email is not None, "emailConfigured": sent})


@router.put("/staff/{staff_id}/role")
async def staff_role(request: Request, staff_id: Id, ctx: Ctx = Depends(get_ctx), me: Staff = Depends(require_staff(MANAGE_STAFF)), body: dict[str, Any] = Depends(json_body)):
    result = await staff_admin.set_role(ctx, me, staff_id, body.get("role"))
    await ctx.session.commit()
    return respond(request, {"staff": result})


@router.put("/staff/{staff_id}/active")
async def staff_active(request: Request, staff_id: Id, ctx: Ctx = Depends(get_ctx), me: Staff = Depends(require_staff(MANAGE_STAFF)), body: dict[str, Any] = Depends(json_body)):
    result = await staff_admin.set_active(ctx, me, staff_id, body.get("active"))
    await ctx.session.commit()
    return respond(request, {"staff": result})


@router.post("/staff/{staff_id}/invite")
async def staff_invite(request: Request, staff_id: Id, ctx: Ctx = Depends(get_ctx), me: Staff = Depends(require_staff(MANAGE_STAFF)), _body: dict[str, Any] = Depends(json_body)):
    result, email = await staff_admin.resend_invite(ctx, me, staff_id)
    await ctx.session.commit()
    if email:
        await send_all([email])
    return respond(request, {"staff": result, "invited": email is not None, "emailConfigured": mailer.configured()})


# ---------------------------------------------------------------------- business settings


@router.get("/business-settings")
async def settings_overview(request: Request, ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(MANAGE_SETTINGS))):
    return respond(request, await business_settings.overview(ctx))


@router.put("/business-settings/general")
async def settings_general(request: Request, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_SETTINGS)), body: dict[str, Any] = Depends(json_body)):
    result = await business_settings.save_general(ctx, staff, body)
    await ctx.session.commit()
    return respond(request, result)


@router.put("/business-settings/collection")
async def settings_collection(request: Request, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_SETTINGS)), body: dict[str, Any] = Depends(json_body)):
    result = await business_settings.save_collection(ctx, staff, body)
    await ctx.session.commit()
    return respond(request, result)


@router.put("/business-settings/commercial")
async def settings_commercial(request: Request, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_SETTINGS)), body: dict[str, Any] = Depends(json_body)):
    result = await business_settings.save_commercial(ctx, staff, body)
    await ctx.session.commit()
    return respond(request, result)


# ---------------------------------------------------------------------- reports


@router.get("/reports/sales")
async def report_sales(request: Request, days: Days = 30, ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(VIEW_SALES_REPORTS))):
    return respond(request, await reports.sales(ctx, days))


@router.get("/reports/sales/export")
async def report_sales_export(days: Days = 30, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(VIEW_SALES_REPORTS))):
    text, n = await reports.sales_csv(ctx, days)
    audit.record(ctx, staff.id, "reports.export", "sales", {"rows": n})
    await ctx.session.commit()
    return _csv(text, f"curry-crafted-sales-report-{date.today().isoformat()}.csv")


@router.get("/reports/products")
async def report_products(request: Request, days: Days = 30, ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(VIEW_PRODUCT_REPORTS))):
    return respond(request, await reports.products(ctx, days))


@router.get("/reports/products/export")
async def report_products_export(days: Days = 30, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(VIEW_PRODUCT_REPORTS))):
    text, n = await reports.products_csv(ctx, days)
    audit.record(ctx, staff.id, "reports.export", "products", {"rows": n})
    await ctx.session.commit()
    return _csv(text, f"curry-crafted-product-report-{date.today().isoformat()}.csv")


@router.get("/reports/operations")
async def report_operations(request: Request, days: Days = 30, ctx: Ctx = Depends(get_ctx), _s: Staff = Depends(require_staff(VIEW_OPERATIONAL_REPORTS))):
    return respond(request, await reports.operations(ctx, days))


@router.get("/reports/operations/export")
async def report_operations_export(days: Days = 30, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(VIEW_OPERATIONAL_REPORTS))):
    text, n = await reports.operations_csv(ctx, days)
    audit.record(ctx, staff.id, "reports.export", "operations", {"rows": n})
    await ctx.session.commit()
    return _csv(text, f"curry-crafted-operations-report-{date.today().isoformat()}.csv")
