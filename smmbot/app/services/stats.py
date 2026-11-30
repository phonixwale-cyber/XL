"""Dashboard and daily-report aggregates."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.enums import LedgerType, OrderStatus, TicketStatus, TransferStatus
from app.db.models import BalanceLedger, ChainTransfer, Invoice, Order, Ticket, User
from app.utils.timeutil import local_day_bounds, utcnow

SALES_STATUSES = [
    OrderStatus.PROCESSING,
    OrderStatus.COMPLETED,
    OrderStatus.PARTIAL,
    OrderStatus.CANCELED,
    OrderStatus.QUEUED,
    OrderStatus.SUBMITTING,
    OrderStatus.UNCERTAIN,
]
TERMINAL = [OrderStatus.COMPLETED, OrderStatus.PARTIAL, OrderStatus.CANCELED]


@dataclass(slots=True)
class PeriodTotals:
    deposits: Decimal
    sales: Decimal
    cost: Decimal
    profit: Decimal
    new_users: int
    orders: int


@dataclass(slots=True)
class Dashboard:
    users_total: int
    users_today: int
    users_7d: int
    active_7d: int
    today: PeriodTotals
    week: PeriodTotals
    month: PeriodTotals
    all: PeriodTotals
    orders_by_status: dict[str, int]
    open_tickets: int
    unmatched: int


class StatsService:
    def __init__(self, session: AsyncSession, tz: ZoneInfo) -> None:
        self.session = session
        self.tz = tz

    async def _sum(self, column: Any, *conds: Any) -> Decimal:
        value = await self.session.scalar(select(func.coalesce(func.sum(column), 0)).where(*conds))
        return Decimal(value or 0)

    async def _count(self, column: Any, *conds: Any) -> int:
        return int(await self.session.scalar(select(func.count(column)).where(*conds)) or 0)

    async def period(self, start: datetime | None, end: datetime | None = None) -> PeriodTotals:
        def window(col: object) -> list[object]:
            conds: list[object] = []
            if start is not None:
                conds.append(col >= start)  # type: ignore[operator]
            if end is not None:
                conds.append(col < end)  # type: ignore[operator]
            return conds

        deposits = await self._sum(
            BalanceLedger.amount, BalanceLedger.type == LedgerType.DEPOSIT, *window(BalanceLedger.created_at)
        )
        sales = await self._sum(
            Order.charge - Order.refunded_amount, Order.status.in_(SALES_STATUSES), *window(Order.created_at)
        )
        cost = await self._sum(Order.cost, Order.status.in_(TERMINAL), *window(Order.created_at))
        profit = await self._sum(Order.profit, Order.status.in_(TERMINAL), *window(Order.created_at))
        new_users = await self._count(User.id, *window(User.created_at))
        orders = await self._count(Order.id, *window(Order.created_at))
        return PeriodTotals(deposits, sales, cost, profit, new_users, orders)

    async def dashboard(self) -> Dashboard:
        now = utcnow()
        today_start, _ = local_day_bounds(self.tz, 0, now)
        week = now - timedelta(days=7)
        month = now - timedelta(days=30)
        status_rows = await self.session.execute(select(Order.status, func.count(Order.id)).group_by(Order.status))
        return Dashboard(
            users_total=await self._count(User.id),
            users_today=await self._count(User.id, User.created_at >= today_start),
            users_7d=await self._count(User.id, User.created_at >= week),
            active_7d=await self._count(User.id, User.last_seen_at >= week),
            today=await self.period(today_start),
            week=await self.period(week),
            month=await self.period(month),
            all=await self.period(None),
            orders_by_status={s.value: int(c) for s, c in status_rows.all()},
            open_tickets=await self._count(Ticket.id, Ticket.status == TicketStatus.OPEN),
            unmatched=await self._count(ChainTransfer.id, ChainTransfer.status == TransferStatus.UNMATCHED),
        )

    async def day(self, day_offset: int = -1) -> PeriodTotals:
        start, end = local_day_bounds(self.tz, day_offset)
        return await self.period(start, end)

    async def network_totals(self, day_offset: int = 0) -> dict[str, tuple[int, Decimal]]:
        start, end = local_day_bounds(self.tz, day_offset)
        rows = await self.session.execute(
            select(Invoice.network, func.count(Invoice.id), func.coalesce(func.sum(Invoice.credited_amount), 0))
            .where(Invoice.paid_at >= start, Invoice.paid_at < end)
            .group_by(Invoice.network)
        )
        return {net: (int(cnt), Decimal(total or 0)) for net, cnt, total in rows.all()}
