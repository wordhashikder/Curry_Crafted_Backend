"""CSV output for the admin exports."""

import csv
import io
from collections.abc import Iterable
from typing import Any


def cell(value: Any) -> str:
    s = "" if value is None else str(value)
    # Spreadsheet formula injection: a leading = + - @ (or tab / CR) would run as a formula in Excel.
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def to_csv(header: list[str], rows: Iterable[list[Any]]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(header)
    for r in rows:
        w.writerow([cell(v) for v in r])
    return buf.getvalue()


def pounds(pence: int | None) -> str:
    return "" if pence is None else f"{pence / 100:.2f}"
