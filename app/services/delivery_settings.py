"""Admin "Delivery Management": delivery days, time slots, order cut-offs, delivery charges and minimum orders.

These live inside the store_config setting. A save changes ONLY the keys listed here (delivery.chilled,
delivery.frozen and chilledSchedule) and keeps every other part of the configuration (rewards, referral, contact,
collection, frozen schedule) exactly as it was. The storefront reads the configuration on every request, so a saved
change is live straight away. Money is handled in pence; weekdays use 0 = Sunday ... 6 = Saturday.
"""

import re
from typing import Any

from sqlalchemy import select

from app.core.context import Ctx
from app.core.http import invalid_fields
from app.models import SiteSetting
from app.services.settings import STORE_CONFIG_KEY, write_setting
from app.utils.coerce import js_trim, whole
from app.utils.dates import iso

MAX_PENCE = 1_000_000  # £10,000: a sanity limit against a mistyped amount
MAX_SLOTS = 8
SLOT_ID = re.compile(r"^[a-z0-9-]{1,20}$")
RANGES = ("chilled", "frozen")


def read(config: dict[str, Any], row: SiteSetting | None = None) -> dict[str, Any]:
    delivery = config.get("delivery", {})
    sched = config.get("chilledSchedule", {})
    return {
        "delivery": {r: {k: delivery.get(r, {}).get(k) for k in ("minOrderPence", "chargePence", "freeOverPence")} for r in RANGES},
        "chilledSchedule": {
            "deliveryWeekdays": sorted(sched.get("deliveryWeekdays", [])),
            "slots": [{"id": s["id"], "label": s["label"]} for s in sched.get("slots", [])],
            "capacityPerSlot": sched.get("capacityPerSlot"),
            "cutoffHour": sched.get("cutoffHour"),
            "cutoffDaysBefore": sched.get("cutoffDaysBefore"),
            "horizonDays": sched.get("horizonDays"),
        },
        "updatedAt": iso(row.updated_at) if row and row.updated_at else None,
        "updatedBy": row.updated_by if row else None,
    }


def _int(value: Any, lo: int, hi: int) -> int | None:
    n = whole(value)
    return n if n is not None and lo <= n <= hi else None


def _money(delivery: dict[str, Any], rng: str, fields: dict[str, str], out: dict[str, Any]) -> None:
    body = delivery.get(rng) if isinstance(delivery.get(rng), dict) else {}
    label = rng.capitalize()
    for key, text, nullable in (("minOrderPence", "minimum order", False), ("chargePence", "delivery charge", False), ("freeOverPence", "free-delivery threshold", True)):
        value = body.get(key)
        field = f"{rng}.{key}"
        if value is None and nullable:
            out[key] = None
            continue
        n = _int(value, 0, MAX_PENCE)
        if n is None:
            fields[field] = f"{label} {text}: enter an amount from £0 to £{MAX_PENCE // 100:,}."
        else:
            out[key] = n


def _slots(raw: Any, existing: list[dict[str, Any]], fields: dict[str, str]) -> list[dict[str, str]]:
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_SLOTS:
        fields["slots"] = f"Add between 1 and {MAX_SLOTS} time slots."
        return []
    known = {s["id"] for s in existing}
    used: set[str] = set()
    out: list[dict[str, str]] = []
    for item in raw:
        label = js_trim(item.get("label")) if isinstance(item, dict) and isinstance(item.get("label"), str) else ""
        if not 1 <= len(label) <= 40:
            fields["slots"] = "Every time slot needs a name of up to 40 characters, for example 10am – 1pm."
            return []
        sid = item.get("id") if isinstance(item.get("id"), str) else ""
        if sid:
            # An existing slot keeps its id (past orders refer to it); the id must be well-formed and not repeated.
            if not SLOT_ID.match(sid) or sid in used:
                fields["slots"] = "Invalid or repeated time slot."
                return []
        else:
            n = 1
            while f"slot-{n}" in used or f"slot-{n}" in known:
                n += 1
            sid = f"slot-{n}"
        used.add(sid)
        out.append({"id": sid, "label": label})
    return out


def validate(body: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    """Returns the cleaned values {"delivery": {...}, "chilledSchedule": {...}} or raises a 422 with field messages."""
    fields: dict[str, str] = {}
    delivery_in = body.get("delivery") if isinstance(body.get("delivery"), dict) else {}
    sched_in = body.get("chilledSchedule") if isinstance(body.get("chilledSchedule"), dict) else {}

    delivery: dict[str, dict[str, Any]] = {}
    for rng in RANGES:
        delivery[rng] = {}
        _money(delivery_in, rng, fields, delivery[rng])

    days_raw = sched_in.get("deliveryWeekdays")
    days = sorted({d for d in days_raw if isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= 6}) if isinstance(days_raw, list) else []
    if not days or len(days) != len(days_raw):
        fields["deliveryWeekdays"] = "Choose at least one delivery day."

    slots = _slots(sched_in.get("slots"), current.get("chilledSchedule", {}).get("slots", []), fields)
    capacity = _int(sched_in.get("capacityPerSlot"), 1, 500)
    if capacity is None:
        fields["capacityPerSlot"] = "Enter how many orders each slot can take (1 to 500)."
    cutoff_hour = _int(sched_in.get("cutoffHour"), 0, 23)
    if cutoff_hour is None:
        fields["cutoffHour"] = "Choose the cut-off hour (0 to 23, 24-hour clock, UK time)."
    cutoff_days = _int(sched_in.get("cutoffDaysBefore"), 0, 7)
    if cutoff_days is None:
        fields["cutoffDaysBefore"] = "Enter how many days before delivery orders close (0 to 7)."
    horizon = _int(sched_in.get("horizonDays"), 1, 60)
    if horizon is None:
        fields["horizonDays"] = "Enter how many days ahead customers can book (1 to 60)."
    elif cutoff_days is not None and horizon < cutoff_days:
        fields["horizonDays"] = "Booking window must be at least as long as the cut-off."

    if fields:
        raise invalid_fields(fields)
    return {
        "delivery": delivery,
        "chilledSchedule": {
            "deliveryWeekdays": days,
            "slots": slots,
            "capacityPerSlot": capacity,
            "cutoffHour": cutoff_hour,
            "cutoffDaysBefore": cutoff_days,
            "horizonDays": horizon,
        },
    }


async def load_row(ctx: Ctx, *, lock: bool = False) -> SiteSetting:
    stmt = select(SiteSetting).where(SiteSetting.key == STORE_CONFIG_KEY)
    if lock:
        stmt = stmt.with_for_update()
    row = await ctx.session.scalar(stmt)
    if row is None or not isinstance(row.value, dict):
        raise RuntimeError("store_config is missing: run the seed (python -m app.seed)")
    return row


async def save(ctx: Ctx, staff_name: str, body: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate and store. Returns (before, after) views for the audit log."""
    row = await load_row(ctx, lock=True)
    config = dict(row.value)
    before = read(config)
    clean = validate(body, config)
    # Merge only the managed keys, keeping any other value stored beside them (for example older extra keys).
    delivery = {rng: {**config.get("delivery", {}).get(rng, {}), **clean["delivery"][rng]} for rng in RANGES}
    config["delivery"] = {**config.get("delivery", {}), **delivery}
    config["chilledSchedule"] = {**config.get("chilledSchedule", {}), **clean["chilledSchedule"]}
    await write_setting(ctx.session, STORE_CONFIG_KEY, config, staff_name)
    return before, read(config)
