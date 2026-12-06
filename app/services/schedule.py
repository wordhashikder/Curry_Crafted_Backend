"""Advance-ordering schedule.

Chilled: bookable delivery days and time slots, with order cut-offs and per-slot capacity.
Frozen: next courier dispatch day and an estimated delivery window.
Collection: Click & Collect days and slots with a minimum lead time.
Calendar dates are Europe/London dates.
"""

from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select

from app.core.context import Ctx
from app.models import Order
from app.utils.dates import LONDON, MONTHS, WEEKDAYS, hour_label, js_weekday

SLOT_HOLD_MINUTES = 30  # unpaid orders hold their slot for this long


def london_now(now: datetime) -> tuple[date, int, int]:
    local = now.astimezone(LONDON)
    return local.date(), local.hour, local.minute


def fmt(d: date, weekday: str | None = None, day: bool = False, month: str | None = None) -> str:
    parts = []
    if weekday:
        name = WEEKDAYS[js_weekday(d)]
        parts.append(name if weekday == "long" else name[:3])
    if day:
        parts.append(str(d.day))
    if month:
        parts.append(MONTHS[d.month - 1] if month == "long" else MONTHS[d.month - 1][:3])
    return " ".join(parts)


async def _slot_counts(ctx: Ctx, kind: str) -> dict[tuple[str, str], int]:
    """How many orders occupy each (date, slot): paid ones, plus checkouts started in the last 30 minutes."""
    key = f"slots:{kind}"
    if key in ctx.cache:
        return ctx.cache[key]
    date_col, slot_col = (Order.chilled_date, Order.chilled_slot_id) if kind == "chilled" else (Order.collection_date, Order.collection_slot_id)
    hold_from = ctx.now - timedelta(minutes=SLOT_HOLD_MINUTES)
    rows = await ctx.session.execute(
        select(date_col, slot_col, func.count())
        .where(date_col.is_not(None), Order.status != "cancelled", or_(Order.payment_status == "paid", Order.created_at > hold_from))
        .group_by(date_col, slot_col)
    )
    counts = {(d, s): n for d, s, n in rows.all()}
    ctx.cache[key] = counts
    return counts


async def slots_taken(ctx: Ctx, day: str, slot_id: str) -> int:
    return (await _slot_counts(ctx, "chilled")).get((day, slot_id), 0)


async def collection_slots_taken(ctx: Ctx, day: str, slot_id: str) -> int:
    return (await _slot_counts(ctx, "collection")).get((day, slot_id), 0)


def get_frozen_estimate(ctx: Ctx) -> dict[str, Any]:
    f = ctx.config["frozenSchedule"]
    today, hour, _ = london_now(ctx.now)
    dispatch = today
    for i in range(21):
        d = today + timedelta(days=i)
        past_cutoff = i == 0 and hour >= f["cutoffHour"]
        if js_weekday(d) in f["dispatchWeekdays"] and not past_cutoff:
            dispatch = d
            break
    start = dispatch + timedelta(days=f["transitDaysMin"])
    end = dispatch + timedelta(days=f["transitDaysMax"])

    def short(d: date) -> str:
        return fmt(d, weekday="short", day=True, month="short")

    return {
        "dispatchDate": dispatch.isoformat(),
        "dispatchLabel": fmt(dispatch, weekday="long", day=True, month="long"),
        "estimateLabel": short(start) if start == end else f"{short(start)} – {short(end)}",
        "cutoffLabel": f"Order by {hour_label(f['cutoffHour'])} on {fmt(dispatch, weekday='long')} for this dispatch",
    }


async def get_chilled_dates(ctx: Ctx) -> list[dict[str, Any]]:
    c = ctx.config["chilledSchedule"]
    today, hour, _ = london_now(ctx.now)
    dates: list[dict[str, Any]] = []
    for i in range(c["horizonDays"] + 1):
        if len(dates) >= 8:
            break
        d = today + timedelta(days=i)
        if js_weekday(d) not in c["deliveryWeekdays"]:
            continue
        cutoff = d - timedelta(days=c["cutoffDaysBefore"])
        is_open = today < cutoff or (today == cutoff and hour < c["cutoffHour"])
        slots = []
        for s in c["slots"]:
            remaining = max(0, c["capacityPerSlot"] - await slots_taken(ctx, d.isoformat(), s["id"]))
            slots.append({"id": s["id"], "label": s["label"], "remaining": remaining, "available": is_open and remaining > 0})
        dates.append(
            {
                "date": d.isoformat(),
                "weekday": fmt(d, weekday="short"),
                "dayLabel": fmt(d, day=True, month="short"),
                "longLabel": fmt(d, weekday="long", day=True, month="long"),
                "cutoffLabel": f"Order by {hour_label(c['cutoffHour'])} on {fmt(cutoff, weekday='long', day=True, month='short')}",
                "open": is_open,
                "slots": slots,
            }
        )
    return dates


async def get_collection_dates(ctx: Ctx) -> list[dict[str, Any]]:
    c = ctx.config["collection"]
    if not c["enabled"]:
        return []
    today, hour, minute = london_now(ctx.now)
    now_hours = hour + minute / 60
    dates: list[dict[str, Any]] = []
    for i in range(c["horizonDays"] + 1):
        if len(dates) >= 8:
            break
        d = today + timedelta(days=i)
        if js_weekday(d) not in c["collectionWeekdays"]:
            continue
        slots = []
        any_bookable = False
        for s in c["slots"]:
            hours_away = i * 24 + s["startHour"] - now_hours
            bookable = hours_away >= c["leadHours"]
            any_bookable = any_bookable or bookable
            remaining = max(0, c["capacityPerSlot"] - await collection_slots_taken(ctx, d.isoformat(), s["id"]))
            slots.append({"id": s["id"], "label": s["label"], "remaining": remaining, "available": bookable and remaining > 0})
        dates.append(
            {
                "date": d.isoformat(),
                "weekday": fmt(d, weekday="short"),
                "dayLabel": fmt(d, day=True, month="short"),
                "longLabel": fmt(d, weekday="long", day=True, month="long"),
                "cutoffLabel": f"Order at least {c['leadHours']} hours before your slot",
                "open": any_bookable,
                "slots": slots,
            }
        )
    return dates


async def get_schedule(ctx: Ctx) -> dict[str, Any]:
    return {"chilled": await get_chilled_dates(ctx), "frozen": get_frozen_estimate(ctx), "collection": await get_collection_dates(ctx)}
