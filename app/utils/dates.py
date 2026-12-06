"""Date helpers. The business runs on Europe/London calendar days."""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

LONDON = ZoneInfo("Europe/London")
WEEKDAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]


def utcnow() -> datetime:
    return datetime.now(UTC)


def iso(d: datetime | None) -> str | None:
    """JavaScript-style ISO timestamp: 2026-12-06T05:49:44.123Z."""
    if d is None:
        return None
    d = d.astimezone(UTC)
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{d.microsecond // 1000:03d}Z"


def js_weekday(d: date) -> int:
    """0 = Sunday … 6 = Saturday, the convention used in the configuration."""
    return (d.weekday() + 1) % 7


def add_months(d: datetime, months: int) -> datetime:
    """Same overflow behaviour as JavaScript's Date.setUTCMonth (31 Jan + 1 month = 3 Mar)."""
    month_index = d.month - 1 + months
    year = d.year + month_index // 12
    month = month_index % 12 + 1
    first = d.replace(year=year, month=month, day=1)
    return first + timedelta(days=d.day - 1)


def london_long_day(d: datetime) -> str:
    """e.g. "Friday 11 December" (en-GB, Europe/London)."""
    local = d.astimezone(LONDON)
    return f"{WEEKDAYS[js_weekday(local.date())]} {local.day} {MONTHS[local.month - 1]}"


def hour_label(hour: int) -> str:
    if hour == 12:
        return "12 noon"
    if hour == 0:
        return "midnight"
    return f"{hour - 12}pm" if hour > 12 else f"{hour}am"
