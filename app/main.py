"""FastAPI application: the single backend for the Curry Crafted storefront and admin dashboard."""

import hmac
import logging
import re
import time
import uuid
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import SecretStr
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.v1.router import api_router
from app.core.config import get_settings
from app.core.database import dispose_engine
from app.core.http import ApiError, respond
from app.core.logging import request_id_var, setup_logging
from app.core.ratelimit import client_key, hit

log = logging.getLogger("app")
SENSITIVE = re.compile(r"(login|register|password|forgot|reset|promo|payment|referral|pay)", re.I)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield
    await dispose_engine()


def create_app() -> FastAPI:
    settings = get_settings()
    setup_logging(settings.log_level)
    app = FastAPI(
        title="Curry Crafted API",
        version="1.0.0",
        lifespan=lifespan,
        docs_url=None if settings.is_production else "/api/docs",
        redoc_url=None,
        openapi_url=None if settings.is_production else "/api/openapi.json",
    )

    @app.middleware("http")
    async def guard(request: Request, call_next):
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
        token = request_id_var.set(rid)
        started = time.perf_counter()
        try:
            response = await _guarded(request, call_next)
            response.headers["x-request-id"] = rid
            response.headers.setdefault("x-content-type-options", "nosniff")
            response.headers.setdefault("cache-control", "no-store")
            ms = round((time.perf_counter() - started) * 1000, 1)
            log.info("request", extra={"method": request.method, "path": request.url.path, "status": response.status_code, "ms": ms})
        finally:
            request_id_var.reset(token)
        return response

    async def _guarded(request: Request, call_next):
        path = request.url.path
        mutating = request.method not in ("GET", "HEAD", "OPTIONS")
        if path.startswith("/api/"):
            # Same-origin (or an allowed origin) only for anything that changes state.
            origin = request.headers.get("origin")
            if mutating and origin and not _origin_ok(origin, request, settings.allowed_origins):
                return JSONResponse({"error": "Cross-site requests are not allowed."}, status_code=403)
            # Throttle per client: tight on credential and payment routes, generous elsewhere.
            # Server-side page rendering from the two Next.js apps (with the shared key) is not throttled.
            if _internal(request, settings.internal_api_key):
                return await call_next(request)
            ip = client_key(request.headers, request.client.host if request.client else "local")
            tight = mutating and bool(SENSITIVE.search(path.removeprefix("/api/v1/")))
            rate = hit(f"t:{ip}", 15, 60) if tight else hit(f"g:{ip}", 90 if mutating else 300, 60)
            if not rate.ok:
                return JSONResponse({"error": "Too many requests. Please wait a moment and try again."}, status_code=429, headers={"retry-after": str(rate.retry_after)})
        return await call_next(request)

    @app.exception_handler(ApiError)
    async def api_error(request: Request, exc: ApiError):
        return respond(request, {"error": exc.error, **exc.extra}, exc.status, exc.cookies)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        # Unknown routes and wrong methods both answer 404, as the original API did.
        if exc.status_code in (404, 405):
            return respond(request, {"error": "Not Found"}, 404)
        return respond(request, {"error": str(exc.detail)}, exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        if any(err.get("loc", [None])[0] == "path" for err in exc.errors()):
            return respond(request, {"error": "Not Found"}, 404)
        return respond(request, {"error": "Invalid request."}, 400)

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        log.exception("unhandled error")
        return respond(request, {"error": "Something went wrong. Please try again."}, 500)

    app.include_router(api_router)
    return app


def _internal(request: Request, key: SecretStr | None) -> bool:
    sent = request.headers.get("x-internal-key")
    return bool(key and sent and hmac.compare_digest(sent.encode(), key.get_secret_value().encode()))


def _origin_ok(origin: str, request: Request, allowed: list[str]) -> bool:
    if origin.rstrip("/") in allowed:
        return True
    try:
        origin_host = urlsplit(origin).netloc
    except ValueError:
        return False
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
    return origin_host == host.split(",")[0].strip()


app = create_app()
