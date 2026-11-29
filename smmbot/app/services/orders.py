"""Order lifecycle: placement (atomic debit), submission states, status updates, refunds."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.enums import LedgerType, OrderStatus
from app.db.models import Order, User
from app.provider.client import OrderState, ProviderOrderStatus
from app.services.catalog import CatalogService
from app.services.fx import FxService
from app.services.pricing import PricingService, Quote
from app.services.settings import SettingsService
from app.services.wallet import WalletService
from app.utils.money import round_down
from app.utils.timeutil import utcnow

log = logging.getLogger(__name__)

FIRST_CHECK_DELAY = timedelta(minutes=2)
UNKNOWN_ALERT_AFTER = timedelta(days=3)
NOT_SENT_RETRY_WINDOW = timedelta(minutes=30)
COST_PLACES = Decimal("0.000001")


class OrderError(Exception):
    pass


class OrderingPausedError(OrderError):
    pass


class ServiceUnavailableError(OrderError):
    pass


class QuantityOutOfRangeError(OrderError):
    def __init__(self, min_qty: int, max_qty: int) -> None:
        super().__init__(f"quantity must be within {min_qty}..{max_qty}")
        self.min_qty = min_qty
        self.max_qty = max_qty


class PriceChangedError(OrderError):
    def __init__(self, quote: Quote) -> None:
        super().__init__("price changed")
        self.quote = quote


class RefundError(OrderError):
    pass


@dataclass(slots=True)
class OrderEvent:
    kind: str  # completed | partial | canceled | failed | uncertain | unknown_stale | resolved
    order_id: int
    user_id: int
    refund: Decimal = Decimal(0)
    detail: str | None = None


def next_check_delay(age: timedelta) -> timedelta:
    """Poll young orders about once a minute, back off to every 15 minutes for long runners."""
    if age < timedelta(minutes=10):
        return timedelta(minutes=1)
    if age < timedelta(hours=1):
        return timedelta(minutes=2)
    if age < timedelta(hours=6):
        return timedelta(minutes=5)
    if age < timedelta(hours=24):
        return timedelta(minutes=10)
    return timedelta(minutes=15)


def partial_refund_amount(charge: Decimal, remains: int, quantity: int) -> Decimal:
    remains = max(0, min(remains, quantity))
    return round_down(charge * remains / quantity)


def compute_cost(order: Order, shop_currency: str) -> Decimal:
    if order.status == OrderStatus.FAILED:
        return Decimal(0)
    if order.provider_charge is not None:
        cur = (order.provider_currency or "INR").upper()
        if cur == "INR":
            return (order.provider_charge * order.fx_rate).quantize(COST_PLACES)
        if cur == shop_currency.upper():
            return order.provider_charge.quantize(COST_PLACES)
    if order.status == OrderStatus.CANCELED:
        return Decimal(0)
    delivered = order.quantity
    if order.status == OrderStatus.PARTIAL and order.remains is not None:
        delivered = max(order.quantity - max(order.remains, 0), 0)
    return (order.provider_rate * order.fx_rate * delivered / Decimal(1000)).quantize(COST_PLACES)


def update_profit(order: Order, shop_currency: str) -> None:
    order.cost = compute_cost(order, shop_currency)
    order.profit = order.charge - order.refunded_amount - order.cost


class OrderService:
    def __init__(self, session: AsyncSession, config: Settings, fx: FxService) -> None:
        self.session = session
        self.config = config
        self.fx = fx
        self.wallet = WalletService(session)
        self.settings = SettingsService(session, config)
        self.pricing = PricingService(session, config, fx)
        self.catalog = CatalogService(session)

    # ------------------------------------------------------------ placement
    async def quote(self, service_id: int, quantity: int) -> Quote:
        service = await self.catalog.get_visible(service_id)
        if service is None:
            raise ServiceUnavailableError("service not available")
        if not service.min_qty <= quantity <= service.max_qty:
            raise QuantityOutOfRangeError(service.min_qty, service.max_qty)
        return await self.pricing.quote(service, quantity)

    async def place(
        self,
        user: User,
        service_id: int,
        link: str,
        quantity: int,
        expected_charge: Decimal | None,
    ) -> Order:
        """Atomic: debit + ledger row + queued order. Raises on any problem without side effects."""
        paused, _ = await self.settings.ordering_paused()
        if paused:
            raise OrderingPausedError("ordering is paused")
        service = await self.catalog.get_visible(service_id)
        if service is None:
            raise ServiceUnavailableError("service not available")
        if not service.min_qty <= quantity <= service.max_qty:
            raise QuantityOutOfRangeError(service.min_qty, service.max_qty)
        quote = await self.pricing.quote(service, quantity)
        if expected_charge is not None and quote.charge != expected_charge:
            raise PriceChangedError(quote)
        async with self.session.begin_nested():
            order = Order(
                user_id=user.id,
                shop_service_id=service.id,
                service_name=service.display_name,
                link=link,
                quantity=quantity,
                currency=quote.currency,
                price_per_1000=quote.price_per_1000,
                charge=quote.charge,
                provider_rate=quote.provider_rate,
                fx_rate=quote.fx_rate,
                status=OrderStatus.QUEUED,
            )
            self.session.add(order)
            await self.session.flush()
            await self.wallet.debit(
                user.id,
                quote.charge,
                LedgerType.ORDER_CHARGE,
                reference=f"order:{order.id}",
                idempotency_key=f"charge:order:{order.id}",
                comment=f"Order #{order.id}",
            )
        return order

    # ------------------------------------------------------------ submitter
    async def claim_next(self, now: datetime | None = None) -> Order | None:
        now = now or utcnow()
        stmt = (
            select(Order)
            .where(
                Order.status == OrderStatus.QUEUED,
                (Order.next_attempt_at.is_(None)) | (Order.next_attempt_at <= now),
            )
            .order_by(Order.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        order = (await self.session.execute(stmt)).scalar_one_or_none()
        if order is None:
            return None
        order.status = OrderStatus.SUBMITTING
        order.attempts += 1
        if order.first_attempt_at is None:
            order.first_attempt_at = now
        await self.session.flush()
        return order

    async def _lock(self, order_id: int) -> Order | None:
        stmt = select(Order).where(Order.id == order_id).with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def mark_submitted(self, order_id: int, provider_order_id: int, now: datetime | None = None) -> None:
        now = now or utcnow()
        order = await self._lock(order_id)
        if order is None or order.status != OrderStatus.SUBMITTING:
            return
        order.status = OrderStatus.PROCESSING
        order.provider_order_id = provider_order_id
        order.submitted_at = now
        order.next_check_at = now + FIRST_CHECK_DELAY
        order.last_error = None
        await self.session.flush()

    async def requeue(self, order_id: int, delay: timedelta, error: str, now: datetime | None = None) -> None:
        now = now or utcnow()
        order = await self._lock(order_id)
        if order is None or order.status != OrderStatus.SUBMITTING:
            return
        order.status = OrderStatus.QUEUED
        order.next_attempt_at = now + delay
        order.last_error = error[:1000]
        await self.session.flush()

    async def mark_uncertain(self, order_id: int, error: str) -> OrderEvent | None:
        order = await self._lock(order_id)
        if order is None or order.status not in (OrderStatus.SUBMITTING, OrderStatus.QUEUED):
            return None
        order.status = OrderStatus.UNCERTAIN
        order.last_error = error[:1000]
        await self.session.flush()
        return OrderEvent("uncertain", order.id, order.user_id, detail=error)

    async def fail_and_refund(self, order_id: int, reason: str, *, actor_id: int | None = None) -> OrderEvent | None:
        order = await self._lock(order_id)
        if order is None or order.status not in (
            OrderStatus.SUBMITTING,
            OrderStatus.QUEUED,
            OrderStatus.UNCERTAIN,
        ):
            return None
        order.status = OrderStatus.FAILED
        order.last_error = reason[:1000]
        order.finished_at = utcnow()
        refunded = await self._refund(
            order,
            order.charge - order.refunded_amount,
            LedgerType.REFUND,
            key=f"refund:order:{order.id}:auto",
            actor_id=actor_id,
            comment=f"Order #{order.id} failed",
        )
        update_profit(order, self.config.shop_currency)
        await self.session.flush()
        return OrderEvent("failed", order.id, order.user_id, refund=refunded, detail=reason)

    async def recover_stuck_submitting(self) -> list[int]:
        """On startup, orders left in `submitting` may or may not exist at the provider."""
        rows = await self.session.execute(
            update(Order)
            .where(Order.status == OrderStatus.SUBMITTING)
            .values(status=OrderStatus.UNCERTAIN, last_error="Bot restarted during submission")
            .returning(Order.id)
        )
        return list(rows.scalars().all())

    async def expire_stale_queued(self, now: datetime | None = None) -> list[OrderEvent]:
        """Orders that could not be submitted for 30 minutes are failed and refunded."""
        now = now or utcnow()
        cutoff = now - NOT_SENT_RETRY_WINDOW
        ids = (
            (
                await self.session.execute(
                    select(Order.id).where(
                        Order.status == OrderStatus.QUEUED,
                        func.coalesce(Order.first_attempt_at, Order.created_at) < cutoff,
                    )
                )
            )
            .scalars()
            .all()
        )
        events = []
        for oid in ids:
            ev = await self.fail_and_refund(oid, "Could not reach the provider for 30 minutes")
            if ev:
                events.append(ev)
        return events

    # ------------------------------------------------------------ poller
    async def due_for_check(self, now: datetime | None = None, limit: int = 50) -> list[int]:
        now = now or utcnow()
        stmt = (
            select(Order.id)
            .where(
                Order.status == OrderStatus.PROCESSING,
                Order.provider_order_id.is_not(None),
                (Order.next_check_at.is_(None)) | (Order.next_check_at <= now),
            )
            .order_by(Order.next_check_at.nulls_first(), Order.id)
            .limit(limit)
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def record_check_error(self, order_id: int, error: str, now: datetime | None = None) -> None:
        now = now or utcnow()
        order = await self._lock(order_id)
        if order is None or order.status != OrderStatus.PROCESSING:
            return
        order.last_error = error[:1000]
        age = now - (order.submitted_at or order.created_at)
        order.next_check_at = now + max(next_check_delay(age), timedelta(minutes=2))
        await self.session.flush()

    async def apply_status(
        self, order_id: int, status: ProviderOrderStatus, now: datetime | None = None
    ) -> OrderEvent | None:
        now = now or utcnow()
        order = await self._lock(order_id)
        if order is None or order.status != OrderStatus.PROCESSING:
            return None
        order.checks += 1
        order.provider_status = status.status_text[:64] or None
        if status.start_count is not None:
            order.start_count = status.start_count
        if status.remains is not None:
            order.remains = status.remains
        if status.charge is not None:
            order.provider_charge = status.charge
        if status.currency:
            order.provider_currency = status.currency[:8]
        order.last_error = None
        age = now - (order.submitted_at or order.created_at)
        state = status.state

        if state in (OrderState.PENDING, OrderState.PROCESSING, OrderState.IN_PROGRESS):
            order.unknown_status_since = None
            order.next_check_at = now + next_check_delay(age)
            await self.session.flush()
            return None

        if state == OrderState.UNKNOWN:
            log.warning("Order %s: unknown provider status %r", order.id, status.status_text)
            if order.unknown_status_since is None:
                order.unknown_status_since = now
            order.next_check_at = now + next_check_delay(age)
            event = None
            if now - order.unknown_status_since >= UNKNOWN_ALERT_AFTER and not order.unknown_alerted:
                order.unknown_alerted = True
                event = OrderEvent("unknown_stale", order.id, order.user_id, detail=status.status_text)
            await self.session.flush()
            return event

        order.finished_at = now
        order.next_check_at = None
        refund = Decimal(0)
        if state == OrderState.COMPLETED:
            order.status = OrderStatus.COMPLETED
            kind = "completed"
        elif state == OrderState.PARTIAL:
            order.status = OrderStatus.PARTIAL
            kind = "partial"
            if status.remains is None:
                log.error("Order %s partial without remains — refund needs manual review", order.id)
            else:
                refund = await self._refund(
                    order,
                    partial_refund_amount(order.charge, status.remains, order.quantity),
                    LedgerType.PARTIAL_REFUND,
                    key=f"refund:order:{order.id}:auto",
                    comment=f"Order #{order.id} partial ({status.remains} not delivered)",
                )
        else:  # CANCELED
            order.status = OrderStatus.CANCELED
            kind = "canceled"
            refund = await self._refund(
                order,
                order.charge - order.refunded_amount,
                LedgerType.REFUND,
                key=f"refund:order:{order.id}:auto",
                comment=f"Order #{order.id} canceled",
            )
        update_profit(order, self.config.shop_currency)
        await self.session.flush()
        return OrderEvent(kind, order.id, order.user_id, refund=refund)

    async def _refund(
        self,
        order: Order,
        amount: Decimal,
        type_: LedgerType,
        *,
        key: str | None,
        comment: str,
        actor_id: int | None = None,
    ) -> Decimal:
        remaining = order.charge - order.refunded_amount
        amount = min(amount, remaining)
        if amount <= 0:
            return Decimal(0)
        result = await self.wallet.credit(
            order.user_id,
            amount,
            type_,
            reference=f"order:{order.id}",
            idempotency_key=key,
            actor_id=actor_id,
            comment=comment,
        )
        if result is None:
            return Decimal(0)
        order.refunded_amount = order.refunded_amount + amount
        return amount

    # ------------------------------------------------------------ admin
    async def admin_refund(self, order_id: int, amount: Decimal | None, actor_id: int) -> Decimal:
        order = await self._lock(order_id)
        if order is None:
            raise RefundError("order not found")
        if order.status in (OrderStatus.QUEUED, OrderStatus.SUBMITTING, OrderStatus.UNCERTAIN):
            raise RefundError("resolve or wait for submission before refunding")
        remaining = order.charge - order.refunded_amount
        if remaining <= 0:
            raise RefundError("nothing left to refund")
        if amount is None:
            amount = remaining
        if amount <= 0 or amount > remaining:
            raise RefundError(f"amount must be between 0.01 and {remaining}")
        type_ = LedgerType.REFUND if amount == remaining else LedgerType.PARTIAL_REFUND
        refunded = await self._refund(
            order, amount, type_, key=None, actor_id=actor_id, comment=f"Manual refund for order #{order.id}"
        )
        update_profit(order, self.config.shop_currency)
        await self.session.flush()
        return refunded

    async def resolve_placed(self, order_id: int, provider_order_id: int) -> bool:
        order = await self._lock(order_id)
        if order is None or order.status != OrderStatus.UNCERTAIN:
            return False
        now = utcnow()
        order.status = OrderStatus.PROCESSING
        order.provider_order_id = provider_order_id
        order.submitted_at = order.submitted_at or now
        order.next_check_at = now
        order.last_error = None
        await self.session.flush()
        return True

    async def resolve_not_placed(self, order_id: int, actor_id: int) -> OrderEvent | None:
        return await self.fail_and_refund(order_id, "Not placed at provider (resolved by staff)", actor_id=actor_id)

    async def force_recheck(self, order_id: int) -> bool:
        order = await self._lock(order_id)
        if order is None or order.status != OrderStatus.PROCESSING:
            return False
        order.next_check_at = utcnow()
        await self.session.flush()
        return True

    # ------------------------------------------------------------ queries
    async def list_for_user(self, user_id: int, offset: int, limit: int) -> tuple[list[Order], int]:
        total = int(await self.session.scalar(select(func.count(Order.id)).where(Order.user_id == user_id)) or 0)
        rows = (
            await self.session.execute(
                select(Order).where(Order.user_id == user_id).order_by(Order.id.desc()).offset(offset).limit(limit)
            )
        ).scalars()
        return list(rows), total

    async def get_for_user(self, user_id: int, order_id: int) -> Order | None:
        order = await self.session.get(Order, order_id)
        if order is None or order.user_id != user_id:
            return None
        return order

    async def list_by_status(
        self, statuses: list[OrderStatus] | None, offset: int, limit: int
    ) -> tuple[list[Order], int]:
        conds = [Order.status.in_(statuses)] if statuses else []
        total = int(await self.session.scalar(select(func.count(Order.id)).where(*conds)) or 0)
        rows = (
            await self.session.execute(
                select(Order).where(*conds).order_by(Order.id.desc()).offset(offset).limit(limit)
            )
        ).scalars()
        return list(rows), total
