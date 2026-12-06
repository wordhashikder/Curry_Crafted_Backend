from typing import Any

from app.core.context import Ctx
from app.models import AuditLog


def record(ctx: Ctx, staff_id: int | None, action: str, target: str | None = None, detail: dict[str, Any] | None = None) -> None:
    ctx.session.add(AuditLog(staff_id=staff_id, action=action, target=target, detail=detail, ip=ctx.ip))
