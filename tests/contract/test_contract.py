"""Contract test: every scenario gets the same status, JSON and cookies from FastAPI as from the original backend.

The baseline is recorded from the original Node backend with run_old.test.ts on the same day (schedule labels
depend on today's date). Point CONTRACT_BASELINE at it to run this test; it is skipped otherwise.
"""

import json
import os
import re
from pathlib import Path
from typing import Any

import pytest

from app.core import ratelimit
from app.services.settings import SiteSettings, override_site_settings
from tests.helpers import Browser, app_client, cookie_ops

BASELINE = os.environ.get("CONTRACT_BASELINE")
SCENARIOS = Path(__file__).parent / "scenarios.json"
ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
# Known, intended differences.
IGNORE = {("GET", "/api/health")}


def normalise(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: normalise(v) for k, v in value.items()}
    if isinstance(value, list):
        return [normalise(v) for v in value]
    if isinstance(value, str) and ISO.match(value):
        return "<timestamp>"
    return value


def first_difference(a: Any, b: Any, path: str = "$") -> str | None:
    if type(a) is not type(b) and not (isinstance(a, (int, float)) and isinstance(b, (int, float))):
        return f"{path}: {a!r} != {b!r}"
    if isinstance(a, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                return f"{path}.{k}: missing on {'old' if k not in a else 'new'}"
            d = first_difference(a[k], b[k], f"{path}.{k}")
            if d:
                return d
        return None
    if isinstance(a, list):
        if len(a) != len(b):
            return f"{path}: length {len(a)} != {len(b)}"
        for i, (x, y) in enumerate(zip(a, b, strict=True)):
            d = first_difference(x, y, f"{path}[{i}]")
            if d:
                return d
        return None
    return None if a == b else f"{path}: {a!r} != {b!r}"


@pytest.mark.skipif(not BASELINE, reason="set CONTRACT_BASELINE to a baseline recorded with run_old.test.ts")
async def test_matches_original_backend() -> None:
    steps = json.loads(SCENARIOS.read_text())
    old = json.loads(Path(BASELINE).read_text())  # type: ignore[arg-type]  # noqa: ASYNC240
    browsers: dict[str, Browser] = {}
    failures = []
    async with app_client() as client:
        for i, (step, expected) in enumerate(zip(steps, old, strict=True)):
            override_site_settings(SiteSettings(frozen_range_enabled=step["frozen"]))
            ratelimit.reset()  # the original in-process calls had no rate limiting
            b = browsers.setdefault(step["jar"], Browser(client))
            r = await b.call(step["method"], step["path"], step["body"] if step["method"] != "GET" and step["method"] != "DELETE" else None)
            if (step["method"], step["path"]) in IGNORE:
                continue
            got = {"status": r.status_code, "data": normalise(r.json()), "cookies": cookie_ops(r)}
            want = {"status": expected["status"], "data": normalise(expected["data"]), "cookies": expected["cookies"]}
            diff = first_difference(want, got)
            if diff:
                failures.append(f"#{i} {step['method']} {step['path']} (frozen={step['frozen']}): {diff}")
    override_site_settings(None)
    assert not failures, f"{len(failures)} of {len(steps)} differ:\n" + "\n".join(failures[:40])
