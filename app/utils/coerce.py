"""Lenient input coercion for untrusted JSON, matching the original storefront API's rules exactly."""

import math
import re
from typing import Any

EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")
PHONE_RE = re.compile(r"^[0-9+()\s-]{7,20}$")

Json = dict[str, Any]

# JavaScript's String.prototype.trim() whitespace set.
_JS_WS = " \t\n\v\f\r                 　﻿"


def js_trim(value: str) -> str:
    return value.strip(_JS_WS)


def text(value: Any, max_len: int = 200) -> str:
    """Trimmed, length-capped string; anything that isn't a string becomes ""."""
    return js_trim(value)[:max_len] if isinstance(value, str) else ""


def num(value: Any) -> float | None:
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    if isinstance(value, str) and js_trim(value) != "":
        try:
            parsed = float(js_trim(value))
        except ValueError:
            return None
        return parsed if math.isfinite(parsed) else None
    return None


def whole(value: Any) -> int | None:
    n = num(value)
    return None if n is None else math.floor(n)


def is_object(value: Any) -> bool:
    return isinstance(value, dict)


def obj(value: Any) -> Json:
    return value if isinstance(value, dict) else {}


def format_price(pence: int) -> str:
    sign = "-" if pence < 0 else ""
    return f"{sign}£{abs(pence) / 100:.2f}"


def count(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"
