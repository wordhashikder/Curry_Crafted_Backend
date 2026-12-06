"""Fixed-window, in-memory rate limiter (one backend instance). Swap `hit` for Redis when running several instances."""

import time
from dataclasses import dataclass


@dataclass
class _Bucket:
    count: int
    reset_at: float


@dataclass(frozen=True)
class RateResult:
    ok: bool
    remaining: int
    retry_after: int


_buckets: dict[str, _Bucket] = {}


def hit(key: str, limit: int, window_s: float, now: float | None = None) -> RateResult:
    now = time.monotonic() if now is None else now
    if len(_buckets) > 5000:
        for k in [k for k, b in _buckets.items() if b.reset_at <= now]:
            del _buckets[k]
    b = _buckets.get(key)
    if b is None or b.reset_at <= now:
        b = _Bucket(0, now + window_s)
        _buckets[key] = b
    b.count += 1
    return RateResult(b.count <= limit, max(0, limit - b.count), max(1, int(-(-(b.reset_at - now) // 1))))


def reset() -> None:
    _buckets.clear()


def client_key(headers: dict[str, str] | object, fallback: str = "local") -> str:
    get = headers.get  # type: ignore[attr-defined]
    fwd = (get("x-forwarded-for") or "").split(",")[0].strip()
    return fwd or get("x-real-ip") or fallback
