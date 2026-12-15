"""A small Stripe client: Checkout Sessions, Refunds and webhook signature checks.

Talks to Stripe's REST API over HTTPS with the secret key from the environment (never stored, never logged, never
sent to a browser). Customers pay on Stripe's own hosted page, so card details never reach this server.
"""

import hashlib
import hmac
import json
import logging
import time
from typing import Any

import httpx

from app.core.config import get_settings
from app.core.http import ApiError

log = logging.getLogger("stripe")
TOLERANCE_SECONDS = 300  # a webhook older than this is rejected, which blocks replays of a captured request


class StripeError(Exception):
    """Stripe refused or couldn't be reached. `message` is safe to show to staff; `code` is Stripe's error code."""

    def __init__(self, message: str, code: str | None = None, status: int = 502):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


def enabled() -> bool:
    return get_settings().stripe_enabled


def webhook_ready() -> bool:
    s = get_settings()
    return bool(s.stripe_webhook_secret and s.stripe_webhook_secret.get_secret_value().strip())


def mode() -> str:
    """"live" or "test", from the key's prefix; "off" when no key is set."""
    s = get_settings()
    if not s.stripe_enabled or not s.stripe_secret_key:
        return "off"
    return "test" if "_test_" in s.stripe_secret_key.get_secret_value() else "live"


def encode(data: dict[str, Any], prefix: str = "") -> list[tuple[str, str]]:
    """Stripe's form encoding: nested dicts become a[b][c], lists become a[0]."""
    out: list[tuple[str, str]] = []
    for key, value in data.items():
        name = f"{prefix}[{key}]" if prefix else str(key)
        if isinstance(value, dict):
            out += encode(value, name)
        elif isinstance(value, list | tuple):
            out += encode({str(i): v for i, v in enumerate(value)}, name)
        elif isinstance(value, bool):
            out.append((name, "true" if value else "false"))
        elif value is not None:
            out.append((name, str(value)))
    return out


async def _request(method: str, path: str, data: dict[str, Any] | None = None, idempotency_key: str | None = None) -> dict[str, Any]:
    settings = get_settings()
    if not settings.stripe_enabled or not settings.stripe_secret_key:
        raise StripeError("Stripe isn't connected.", "not_configured", 503)
    headers = {"Authorization": f"Bearer {settings.stripe_secret_key.get_secret_value().strip()}"}
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    try:
        async with httpx.AsyncClient(base_url=settings.stripe_api_base.rstrip("/"), timeout=httpx.Timeout(20.0, connect=8.0)) as client:
            res = await client.request(method, path, data=encode(data) if data else None, headers=headers)
    except httpx.HTTPError as exc:
        log.warning("stripe unreachable: %s", type(exc).__name__)
        raise StripeError("Stripe couldn't be reached. Please try again in a moment.", "unreachable", 503) from None
    try:
        body = res.json()
    except ValueError:
        body = {}
    if res.status_code >= 400:
        err = body.get("error", {}) if isinstance(body, dict) else {}
        log.warning("stripe error %s %s: %s %s", method, path, res.status_code, err.get("code") or err.get("type"))
        raise StripeError(str(err.get("message") or "Stripe rejected the request."), err.get("code"), res.status_code)
    return body if isinstance(body, dict) else {}


async def create_checkout_session(
    *, reference: str, total_pence: int, email: str, description: str, success_url: str, cancel_url: str, expires_at: int
) -> dict[str, Any]:
    """One hosted Checkout page for the order's exact total (discounts, rewards and delivery are already inside it)."""
    return await _request(
        "POST",
        "/v1/checkout/sessions",
        {
            "mode": "payment",
            "client_reference_id": reference,
            "customer_email": email,
            "success_url": success_url,
            "cancel_url": cancel_url,
            "expires_at": expires_at,
            "metadata": {"order_reference": reference},
            "payment_intent_data": {"metadata": {"order_reference": reference}, "description": f"Curry Crafted order {reference}"},
            "line_items": [
                {
                    "quantity": 1,
                    "price_data": {"currency": "gbp", "unit_amount": total_pence, "product_data": {"name": f"Curry Crafted order {reference}", "description": description[:300] or None}},
                }
            ],
        },
        idempotency_key=f"checkout-{reference}",
    )


async def retrieve_session(session_id: str) -> dict[str, Any]:
    return await _request("GET", f"/v1/checkout/sessions/{session_id}?expand[]=payment_intent.latest_charge")


async def expire_session(session_id: str) -> None:
    try:
        await _request("POST", f"/v1/checkout/sessions/{session_id}/expire")
    except StripeError:
        pass  # already completed or expired: nothing to undo


async def create_refund(*, payment_intent_id: str, amount_pence: int, idempotency_key: str, reference: str, reason: str) -> dict[str, Any]:
    return await _request(
        "POST",
        "/v1/refunds",
        {"payment_intent": payment_intent_id, "amount": amount_pence, "reason": "requested_by_customer", "metadata": {"order_reference": reference, "note": reason[:400]}},
        idempotency_key=idempotency_key,
    )


def sign(payload: bytes, secret: str, timestamp: int | None = None) -> str:
    """Builds a Stripe-Signature header. Used by the tests to play Stripe."""
    t = int(timestamp if timestamp is not None else time.time())
    digest = hmac.new(secret.encode(), f"{t}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={t},v1={digest}"


def verify_webhook(payload: bytes, header: str | None, secret: str, now: float | None = None) -> dict[str, Any]:
    """Checks the signature and age, then returns the event. Raises ApiError(400) for anything that doesn't verify."""
    bad = ApiError("Invalid signature.", 400)
    if not header or not secret:
        raise bad
    parts: dict[str, list[str]] = {}
    for item in header.split(","):
        k, _, v = item.strip().partition("=")
        parts.setdefault(k, []).append(v)
    try:
        timestamp = int(parts.get("t", [""])[0])
    except ValueError:
        raise bad from None
    if abs((now if now is not None else time.time()) - timestamp) > TOLERANCE_SECONDS:
        raise bad
    expected = hmac.new(secret.encode(), f"{timestamp}.".encode() + payload, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, candidate) for candidate in parts.get("v1", [])):
        raise bad
    try:
        event = json.loads(payload)
    except ValueError:
        raise bad from None
    if not isinstance(event, dict) or not isinstance(event.get("id"), str) or not isinstance(event.get("type"), str):
        raise bad
    return event
