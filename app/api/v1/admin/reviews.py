"""Admin Reviews module API.

    GET /admin/reviews?status=&q=&page=   reviews (newest first), counts per status and the homepage switch
    PUT /admin/reviews/homepage           turn the homepage reviews section on or off (Super Admin)
    PUT /admin/reviews/{id}/status        approve, reject, or send back to pending

Every change is audit-logged. JSON bodies are required for changes (CSRF protection, see deps.json_body).
"""

from typing import Any

from fastapi import APIRouter, Depends, Path, Query, Request

from app.api.deps import get_ctx, json_body, require_staff
from app.core.context import Ctx
from app.core.http import ApiError, respond
from app.core.permissions import MANAGE_REVIEWS, MANAGE_SETTINGS
from app.models import Staff
from app.services import reviews as svc

router = APIRouter(prefix="/admin/reviews")

ReviewId = Path(ge=1, le=2_147_483_647)


@router.get("")
async def list_reviews(
    request: Request,
    status: str = "",
    q: str = "",
    page: int = Query(1, ge=1, le=100_000),
    ctx: Ctx = Depends(get_ctx),
    _staff: Staff = Depends(require_staff(MANAGE_REVIEWS)),
):
    return respond(request, await svc.list_admin(ctx, status, q, page))


# Declared before "/{id}/status" so "homepage" is never read as a review id.
@router.put("/homepage")
async def set_homepage(request: Request, ctx: Ctx = Depends(get_ctx), staff: Staff = Depends(require_staff(MANAGE_SETTINGS)), body: dict[str, Any] = Depends(json_body)):
    enabled = body.get("enabled")
    if not isinstance(enabled, bool):
        raise ApiError("Invalid value.", 422)
    return respond(request, {"homepage": await svc.set_homepage(ctx, staff, enabled)})


@router.put("/{review_id}/status")
async def set_status(
    request: Request,
    review_id: int = ReviewId,
    ctx: Ctx = Depends(get_ctx),
    staff: Staff = Depends(require_staff(MANAGE_REVIEWS)),
    body: dict[str, Any] = Depends(json_body),
):
    status = body.get("status")
    return respond(request, {"review": await svc.set_status(ctx, staff, review_id, status if isinstance(status, str) else "")})
