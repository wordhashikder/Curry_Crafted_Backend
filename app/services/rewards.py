"""Loyalty point balances."""

from sqlalchemy import func, select

from app.core.context import Ctx
from app.models import RewardTransaction


async def reward_balance(ctx: Ctx, customer_id: int) -> int:
    total = await ctx.session.scalar(select(func.coalesce(func.sum(RewardTransaction.points), 0)).where(RewardTransaction.customer_id == customer_id))
    return max(0, int(total or 0))
