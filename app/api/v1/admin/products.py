"""Admin Products module API.

    GET    /admin/products                 list (+ filters q, category, range, status, availability) and form options
    GET    /admin/products/export          the same list as a CSV file
    GET    /admin/products/{id}            one product
    POST   /admin/products                 create
    PUT    /admin/products/{id}            update (the whole form)
    PUT    /admin/products/{id}/active     activate / deactivate (shown on / hidden from the website)
    DELETE /admin/products/{id}            delete permanently
    POST   /admin/products/images          upload a cover or gallery image to Cloudinary (multipart, field "file")

Product Managers and the Super Admin can manage products; only the Super Admin can delete them. Every change is
audit-logged. JSON bodies are required for changes (CSRF protection, see deps.json_body); the image upload is
covered by the Origin check in app/main.py.
"""

import re
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, File, Path, Query, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy.exc import IntegrityError

from app.api.deps import get_ctx, json_body, require_staff
from app.core.context import Ctx
from app.core.http import ApiError, respond
from app.core.permissions import DELETE_PRODUCTS, MANAGE_PRODUCTS
from app.models import MediaAsset, Product, Staff
from app.services import audit, categories_admin, media
from app.services import products_admin as svc

router = APIRouter(prefix="/admin/products")

ProductId = Path(ge=1, le=2_147_483_647)


def _filters(q: str, category: str, range_: str, status: str, availability: str) -> dict[str, str]:
    return {
        "q": q.strip()[:80],
        "category": category if re.fullmatch(r"[a-z0-9-]{1,40}", category) else "",
        "range_": range_ if range_ in ("chilled", "frozen", "both") else "",
        "state": status if status in ("active", "deactivated") else "",
        "avail": availability if availability in ("available", "unavailable") else "",
    }


async def _rows(ctx: Ctx, filters: dict[str, str]) -> tuple[list[dict[str, Any]], int]:
    everyone = await svc.all_products(ctx.session)
    names = {p.id: p.name for p in everyone}
    labels = await categories_admin.labels(ctx.session)
    rows = [svc.admin_dto(p, names, ctx.frozen_enabled, labels) for p in everyone if svc.matches(p, **filters)]
    return rows, len(everyone)


async def _one(ctx: Ctx, p: Product) -> dict[str, Any]:
    names = {x.id: x.name for x in await svc.all_products(ctx.session)}
    return svc.admin_dto(p, names, ctx.frozen_enabled, await categories_admin.labels(ctx.session))


@router.get("")
async def list_products(
    request: Request,
    q: str = "",
    category: str = "",
    range_: str = Query("", alias="range"),
    status: str = "",
    availability: str = "",
    ctx: Ctx = Depends(get_ctx),
    _staff: Staff = Depends(require_staff(MANAGE_PRODUCTS)),
):
    rows, total = await _rows(ctx, _filters(q, category, range_, status, availability))
    return respond(request, {"products": rows, "total": total, "frozenRangeEnabled": ctx.frozen_enabled, "options": await svc.options(ctx.session)})


@router.get("/export")
async def export_products(
    q: str = "",
    category: str = "",
    range_: str = Query("", alias="range"),
    status: str = "",
    availability: str = "",
    ctx: Ctx = Depends(get_ctx),
    staff: Staff = Depends(require_staff(MANAGE_PRODUCTS)),
):
    rows, _ = await _rows(ctx, _filters(q, category, range_, status, availability))
    audit.record(ctx, staff.id, "products.export", None, {"rows": len(rows)})
    await ctx.session.commit()
    filename = f"curry-crafted-products-{date.today().isoformat()}.csv"
    return Response(
        svc.to_csv(rows),
        media_type="text/csv; charset=utf-8",
        headers={"content-disposition": f'attachment; filename="{filename}"', "cache-control": "no-store"},
    )


@router.post("/images")
async def upload_image(
    request: Request,
    file: UploadFile = File(...),
    ctx: Ctx = Depends(get_ctx),
    staff: Staff = Depends(require_staff(MANAGE_PRODUCTS)),
):
    """Stores the original file on Cloudinary, unchanged (never cropped), and records it in the media library."""
    limit = media.get_settings().media_max_bytes
    data = await file.read(limit + 1)
    mime = media.validate(data, file.content_type)
    if not mime.startswith("image/"):
        raise ApiError("Product images must be JPG, PNG, WebP, AVIF or GIF.", 415)
    result = media.upload(data, mime, folder="products")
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
    audit.record(ctx, staff.id, "products.image_upload", asset.public_id, {"bytes": asset.bytes})
    await ctx.session.commit()
    return respond(request, {"image": {"url": asset.url, "width": asset.width, "height": asset.height, "originalFilename": asset.original_filename}}, 201)


@router.get("/{product_id}")
async def get_product(request: Request, product_id: int = ProductId, ctx: Ctx = Depends(get_ctx), _staff: Staff = Depends(require_staff(MANAGE_PRODUCTS))):
    p = await svc.get_product(ctx.session, product_id)
    return respond(request, {"product": await _one(ctx, p)})


async def _commit(ctx: Ctx) -> None:
    try:
        await ctx.session.commit()
    except IntegrityError as err:
        await ctx.session.rollback()
        raise ApiError("Another product already uses this name or SKU. Please change it and save again.", 409) from err


@router.post("")
async def create_product(request: Request, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_PRODUCTS)), body: dict[str, Any] = Depends(json_body)):
    values = await svc.parse_product(ctx.session, body, None)
    if not values["sku"]:
        values["sku"] = await svc.next_sku(ctx.session, values["category"])
    values.setdefault("max_per_order", 12)
    p = Product(
        slug=await svc.unique_slug(ctx.session, values["name"]),
        nutrition=None,
        popularity=0,
        created_at=ctx.now,
        **values,
    )
    ctx.session.add(p)
    await ctx.session.flush()
    audit.record(ctx, staff.id, "products.create", p.slug, {"name": p.name, "sku": p.sku, "cover": bool(p.image), "gallery": max(0, len(p.gallery) - bool(p.image))})
    await _commit(ctx)
    return respond(request, {"product": await _one(ctx, p)}, 201)


@router.put("/{product_id}")
async def update_product(
    request: Request,
    product_id: int = ProductId,
    ctx: Ctx = Depends(get_ctx),
    staff: Staff = Depends(require_staff(MANAGE_PRODUCTS)),
    body: dict[str, Any] = Depends(json_body),
):
    p = await svc.get_product(ctx.session, product_id, lock=True)
    values = await svc.parse_product(ctx.session, body, p)
    if not values["sku"]:
        values["sku"] = p.sku or await svc.next_sku(ctx.session, values["category"])
    diff = svc.changes(p, values)
    for key, value in values.items():
        setattr(p, key, value)
    p.updated_at = ctx.now
    audit.record(ctx, staff.id, "products.update", p.slug, diff)
    await _commit(ctx)
    return respond(request, {"product": await _one(ctx, p)})


@router.put("/{product_id}/active")
async def set_active(
    request: Request,
    product_id: int = ProductId,
    ctx: Ctx = Depends(get_ctx),
    staff: Staff = Depends(require_staff(MANAGE_PRODUCTS)),
    body: dict[str, Any] = Depends(json_body),
):
    active = body.get("active")
    if not isinstance(active, bool):
        raise ApiError("Invalid value.", 422)
    p = await svc.get_product(ctx.session, product_id, lock=True)
    if p.active != active:
        p.active = active
        p.updated_at = ctx.now
        audit.record(ctx, staff.id, "products.activate" if active else "products.deactivate", p.slug, {"name": p.name})
        await ctx.session.commit()
    return respond(request, {"product": await _one(ctx, p)})


@router.delete("/{product_id}")
async def delete_product(request: Request, product_id: int = ProductId, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(DELETE_PRODUCTS))):
    p = await svc.get_product(ctx.session, product_id, lock=True)
    slug, name, sku = p.slug, p.name, p.sku
    await svc.delete_product(ctx, p, staff.id)
    audit.record(ctx, staff.id, "products.delete", slug, {"name": name, "sku": sku})
    await ctx.session.commit()
    return respond(request, {"deleted": {"id": product_id, "name": name}})
