"""Admin dashboard API: staff sign-in, Frozen range switch, Delivery Management settings, dashboard figures and media uploads."""

from typing import Any

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from sqlalchemy import select

from app.api.deps import get_ctx, json_body, require_staff
from app.core.context import Ctx
from app.core.http import ApiError, CookieOp, respond
from app.core.permissions import MANAGE_MEDIA, MANAGE_SETTINGS, VIEW_DASHBOARD
from app.models import MediaAsset, Staff
from app.services import audit, delivery_settings, identity, media, staff_auth
from app.services.dashboard import dashboard
from app.services.settings import FROZEN_RANGE_KEY, read_frozen_state, write_setting
from app.utils.dates import iso

router = APIRouter(prefix="/admin")


# The three auth routes below are kept for the dashboard build that is already deployed. New code uses /auth/*.
@router.post("/auth/login", include_in_schema=False)
async def login(request: Request, ctx: Ctx = Depends(get_ctx), body: dict[str, Any] = Depends(json_body)):
    result = await identity.login(ctx, {**body, "audience": "dashboard"})
    await ctx.session.commit()
    return respond(request, {"staff": staff_auth.staff_dto(result.principal.staff)}, cookies=[result.cookie])  # type: ignore[arg-type]


@router.post("/auth/logout", include_in_schema=False)
async def logout(request: Request, ctx: Ctx = Depends(get_ctx), _body: dict[str, Any] = Depends(json_body)):
    await staff_auth.logout(ctx)
    await ctx.session.commit()
    return respond(request, {"staff": None}, cookies=[CookieOp(staff_auth.ADMIN_SESSION_COOKIE, "", 0)])


@router.get("/auth/me", include_in_schema=False)
async def me(request: Request, staff: Staff = Depends(require_staff(VIEW_DASHBOARD, allow_password_change=True))):
    return respond(request, {"staff": staff_auth.staff_dto(staff)})


@router.post("/auth/password", include_in_schema=False)
async def change_password(
    request: Request,
    ctx: Ctx = Depends(get_ctx),
    staff: Staff = Depends(require_staff(VIEW_DASHBOARD, allow_password_change=True)),
    body: dict[str, Any] = Depends(json_body),
):
    await staff_auth.change_password(ctx, staff, body)
    await ctx.session.commit()
    return respond(request, {"staff": staff_auth.staff_dto(staff)})


@router.get("/account", summary="Your own account")
async def get_account(request: Request, staff: Staff = Depends(require_staff(VIEW_DASHBOARD))):
    return respond(request, {"account": staff_auth.account_dto(staff)})


@router.put("/account", summary="Update your own account")
async def update_account(
    request: Request,
    ctx: Ctx = Depends(get_ctx),
    staff: Staff = Depends(require_staff(VIEW_DASHBOARD)),
    body: dict[str, Any] = Depends(json_body),
):
    """Only the display name can be changed here. Every staff role may use it, and only on their own account."""
    await staff_auth.update_profile(ctx, staff, body)
    await ctx.session.commit()
    return respond(request, {"account": staff_auth.account_dto(staff)})


@router.get("/settings/frozen-range")
async def get_frozen(request: Request, ctx: Ctx = Depends(get_ctx), _staff: Staff = Depends(require_staff(VIEW_DASHBOARD))):
    return respond(request, {"state": await read_frozen_state(ctx.session)})


@router.put("/settings/frozen-range")
async def set_frozen(request: Request, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_SETTINGS)), body: dict[str, Any] = Depends(json_body)):
    enabled = body.get("enabled")
    if not isinstance(enabled, bool):
        raise ApiError("Invalid value.", 422)
    before = (await read_frozen_state(ctx.session))["enabled"]
    await write_setting(ctx.session, FROZEN_RANGE_KEY, enabled, staff.name)
    audit.record(ctx, staff.id, "settings.frozen_range", FROZEN_RANGE_KEY, {"from": before, "to": enabled})
    await ctx.session.commit()
    return respond(request, {"state": await read_frozen_state(ctx.session)})


@router.get("/dashboard")
async def get_dashboard(request: Request, ctx: Ctx = Depends(get_ctx), _staff: Staff = Depends(require_staff(VIEW_DASHBOARD))):
    return respond(request, await dashboard(ctx))


def media_dto(m: MediaAsset) -> dict[str, Any]:
    return {
        "id": m.id,
        "publicId": m.public_id,
        "url": m.url,
        "resourceType": m.resource_type,
        "format": m.format,
        "bytes": m.bytes,
        "width": m.width,
        "height": m.height,
        "originalFilename": m.original_filename,
        "createdAt": iso(m.created_at),
    }


@router.get("/media")
async def list_media(request: Request, ctx: Ctx = Depends(get_ctx), _staff: Staff = Depends(require_staff(MANAGE_MEDIA))):
    rows = (await ctx.session.scalars(select(MediaAsset).order_by(MediaAsset.id.desc()).limit(200))).all()
    return respond(request, {"media": [media_dto(m) for m in rows]})


@router.post("/media")
async def upload_media(
    request: Request,
    file: UploadFile = File(...),
    folder: str = Form("uploads", pattern=r"^[a-z0-9-]{1,40}$"),
    ctx: Ctx = Depends(get_ctx),
    staff: Staff = Depends(require_staff(MANAGE_MEDIA)),
):
    limit = media.get_settings().media_max_bytes
    data = await file.read(limit + 1)
    mime = media.validate(data, file.content_type)
    result = media.upload(data, mime, folder=folder)
    asset = MediaAsset(
        public_id=result["public_id"],
        url=result["secure_url"],
        resource_type=result.get("resource_type", "image"),
        format=result.get("format"),
        bytes=result.get("bytes"),
        width=result.get("width"),
        height=result.get("height"),
        original_filename=(file.filename or "")[:200] or None,
        uploaded_by=staff.id,
    )
    ctx.session.add(asset)
    await ctx.session.flush()
    audit.record(ctx, staff.id, "media.upload", asset.public_id, {"bytes": asset.bytes})
    await ctx.session.commit()
    return respond(request, {"media": media_dto(asset)}, 201)


@router.get("/settings/delivery")
async def get_delivery(request: Request, ctx: Ctx = Depends(get_ctx), _staff: Staff = Depends(require_staff(VIEW_DASHBOARD))):
    row = await delivery_settings.load_row(ctx)
    return respond(request, {"settings": delivery_settings.read(row.value, row)})


@router.put("/settings/delivery")
async def set_delivery(request: Request, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_SETTINGS)), body: dict[str, Any] = Depends(json_body)):
    before, after = await delivery_settings.save(ctx, staff.name, body)
    changed = {k: {"from": before[k], "to": after[k]} for k in ("delivery", "chilledSchedule") if before[k] != after[k]}
    audit.record(ctx, staff.id, "settings.delivery", "store_config", changed or {"unchanged": True})
    await ctx.session.commit()
    row = await delivery_settings.load_row(ctx)
    return respond(request, {"settings": delivery_settings.read(row.value, row)})
