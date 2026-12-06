"""Site-wide settings and business rules, stored in the site_settings table.

frozen_range_enabled: the admin "Frozen range" switch. OFF (the default) makes the storefront Chilled only:
frozen products, bundles, delivery options and copy are hidden, and frozen items can't be viewed, quoted or
ordered. Frozen product data itself is never changed. The value is cached for a few seconds; if it can't be
read the website fails safe to Chilled only.

store_config: delivery, schedule, rewards, referral, contact and collection rules (seeded from seed.json).
"""

import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import SiteSetting

log = logging.getLogger(__name__)

FROZEN_RANGE_KEY = "frozen_range_enabled"
STORE_CONFIG_KEY = "store_config"
CACHE_S = 3.0


@dataclass(frozen=True)
class SiteSettings:
    frozen_range_enabled: bool = False

    def dto(self) -> dict[str, Any]:
        return {"frozenRangeEnabled": self.frozen_range_enabled}


_cache: tuple[SiteSettings, float] | None = None
_override: SiteSettings | None = None


async def load_site_settings(session: AsyncSession) -> SiteSettings:
    global _cache
    if _override is not None:
        return _override
    if _cache and time.monotonic() - _cache[1] < CACHE_S:
        return _cache[0]
    value = SiteSettings()
    try:
        raw = await session.scalar(select(SiteSetting.value).where(SiteSetting.key == FROZEN_RANGE_KEY))
        value = SiteSettings(frozen_range_enabled=raw is True)
    except Exception as err:  # noqa: BLE001 - fail safe: Chilled only
        log.error("could not read site settings, using defaults (Frozen range OFF): %s", err)
        await session.rollback()
    _cache = (value, time.monotonic())
    return value


def override_site_settings(value: SiteSettings | None) -> None:
    """Tests only: pin the settings instead of reading the database (None to clear)."""
    global _override, _cache
    _override = value
    _cache = None


def clear_cache() -> None:
    global _cache
    _cache = None


async def load_store_config(session: AsyncSession) -> dict[str, Any]:
    raw = await session.scalar(select(SiteSetting.value).where(SiteSetting.key == STORE_CONFIG_KEY))
    if not isinstance(raw, dict):
        raise RuntimeError("store_config is missing: run the seed (python -m app.seed)")
    return raw


async def read_frozen_state(session: AsyncSession) -> dict[str, Any]:
    row = await session.get(SiteSetting, FROZEN_RANGE_KEY)
    return {
        "enabled": bool(row and row.value is True),
        "updatedAt": row.updated_at.astimezone(UTC).isoformat().replace("+00:00", "Z") if row and row.updated_at else None,
        "updatedBy": row.updated_by if row else None,
    }


async def write_setting(session: AsyncSession, key: str, value: Any, updated_by: str | None) -> None:
    stmt = insert(SiteSetting).values(key=key, value=value, updated_at=datetime.now(UTC), updated_by=updated_by)
    stmt = stmt.on_conflict_do_update(
        index_elements=[SiteSetting.key], set_={"value": stmt.excluded.value, "updated_at": stmt.excluded.updated_at, "updated_by": stmt.excluded.updated_by}
    )
    await session.execute(stmt)
    clear_cache()
