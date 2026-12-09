"""Per-request context: database session, the site settings and business rules for this request, and cookies.

Settings are read once per request (as the original storefront did), so every service in a request sees the
same Frozen range state.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.settings import SiteSettings
from app.utils import dates


@dataclass
class Ctx:
    session: AsyncSession
    settings: SiteSettings
    config: dict[str, Any]
    cookies: dict[str, str] = field(default_factory=dict)
    ip: str = "local"
    now: datetime = field(default_factory=lambda: dates.utcnow())  # looked up at call time so tests can pin the clock
    cache: dict[str, Any] = field(default_factory=dict)

    @property
    def frozen_enabled(self) -> bool:
        return self.settings.frozen_range_enabled

    def range_live(self, range_: str) -> bool:
        return range_ in ("chilled", "both") or self.frozen_enabled
