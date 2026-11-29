"""Order submitter, status poller and provider health (low balance alerts, auto-resume)."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from app.bot.notifications import notify_order_event
from app.db.models import Order, ShopService
from app.provider.client import (
    ProviderApiError,
    ProviderBadResponseError,
    ProviderError,
    ProviderErrorCode,
    ProviderMaybeSentError,
    ProviderNotConfiguredError,
    ProviderNotSentError,
)
from app.services.catalog import CatalogService
from app.services.orders import NOT_SENT_RETRY_WINDOW, OrderEvent, OrderService
from app.services.settings import SettingsService
from app.utils.timeutil import utcnow
from app.workers.base import Worker

log = logging.getLogger(__name__)

PAUSE_FUNDS = "provider_funds"
PAUSE_KEY = "provider_key"
MAX_ORDERS_PER_TICK = 20


def retry_delay(attempts: int, base: float = 5.0, cap: float = 120.0) -> timedelta:
    return timedelta(seconds=min(base * (2 ** max(attempts - 1, 0)), cap))


class OrderSubmitterWorker(Worker):
    """Submits queued orders one at a time (never in parallel bursts)."""

    name = "order_submitter"
    interval = 5.0

    async def on_start(self) -> None:
        async with self.ctx.sessionmaker() as session:
            ids = await OrderService(session, self.ctx.config, self.ctx.fx).recover_stuck_submitting()
            await session.commit()
        for oid in ids:
            log.warning("Order %s was stuck in submitting at startup -> uncertain", oid)
            async with self.ctx.sessionmaker() as session:
                order = await session.get(Order, oid)
            if order is not None:
                await notify_order_event(
                    self.ctx, OrderEvent("uncertain", oid, order.user_id, detail="Bot restarted during submission")
                )

    async def _notify(self, events: list[OrderEvent | None]) -> None:
        for event in events:
            if event is not None:
                await notify_order_event(self.ctx, event)

    async def tick(self) -> float | None:
        ctx = self.ctx
        async with ctx.sessionmaker() as session:
            events = await OrderService(session, ctx.config, ctx.fx).expire_stale_queued()
            await session.commit()
            paused, _ = await SettingsService(session, ctx.config).ordering_paused()
        await self._notify(list(events))
        if paused or not ctx.provider.configured:
            return 30.0
        for _ in range(MAX_ORDERS_PER_TICK):
            async with ctx.sessionmaker() as session:
                order = await OrderService(session, ctx.config, ctx.fx).claim_next()
                if order is None:
                    return None
                shop = await session.get(ShopService, order.shop_service_id)
                provider_id = shop.provider_service.provider_id if shop else None
                await session.commit()
            backoff = await self.submit(order.id, provider_id, order.link, order.quantity)
            if backoff:
                return backoff
        return 0.5

    async def submit(self, order_id: int, provider_service_id: int | None, link: str, quantity: int) -> float | None:
        """Send one claimed order. Returns a delay if the whole queue should back off."""
        ctx = self.ctx
        if provider_service_id is None:
            await self._fail(order_id, "Shop service missing", "service")
            return None
        try:
            provider_order_id = await ctx.provider.add_order(provider_service_id, link, quantity)
        except ProviderApiError as exc:
            return await self._handle_api_error(order_id, exc)
        except ProviderNotSentError as exc:
            await self._not_sent(order_id, str(exc))
            return 10.0
        except ProviderNotConfiguredError as exc:
            async with ctx.sessionmaker() as session:
                await OrderService(session, ctx.config, ctx.fx).requeue(order_id, timedelta(minutes=1), str(exc))
                await session.commit()
            return 60.0
        except (ProviderMaybeSentError, ProviderBadResponseError) as exc:
            # The order may exist at the provider and there is no idempotency key: never retry.
            async with ctx.sessionmaker() as session:
                event = await OrderService(session, ctx.config, ctx.fx).mark_uncertain(order_id, str(exc))
                await session.commit()
            await self._notify([event])
            return None
        async with ctx.sessionmaker() as session:
            await OrderService(session, ctx.config, ctx.fx).mark_submitted(order_id, provider_order_id)
            await session.commit()
        log.info("Order %s submitted as provider order %s", order_id, provider_order_id)
        return None

    async def _fail(self, order_id: int, reason: str, reason_key: str) -> None:
        async with self.ctx.sessionmaker() as session:
            event = await OrderService(session, self.ctx.config, self.ctx.fx).fail_and_refund(order_id, reason)
            await session.commit()
        if event is not None:
            event.detail = reason_key
        await self._notify([event])

    async def _not_sent(self, order_id: int, error: str) -> None:
        ctx = self.ctx
        async with ctx.sessionmaker() as session:
            order = await session.get(Order, order_id)
            first = order.first_attempt_at if order else None
            attempts = order.attempts if order else 1
        if first is not None and utcnow() - first >= NOT_SENT_RETRY_WINDOW:
            await self._fail(order_id, f"Provider unreachable for 30 minutes: {error}", "timeout")
            return
        async with ctx.sessionmaker() as session:
            await OrderService(session, ctx.config, ctx.fx).requeue(order_id, retry_delay(attempts), error)
            await session.commit()

    async def _handle_api_error(self, order_id: int, exc: ProviderApiError) -> float | None:
        ctx = self.ctx
        code = exc.code
        if code == ProviderErrorCode.TOO_MANY_REQUESTS:
            async with ctx.sessionmaker() as session:
                await OrderService(session, ctx.config, ctx.fx).requeue(order_id, timedelta(seconds=5), exc.message)
                await session.commit()
            return 5.0
        if code in (ProviderErrorCode.NOT_ENOUGH_FUNDS, ProviderErrorCode.INVALID_KEY):
            reason = PAUSE_FUNDS if code == ProviderErrorCode.NOT_ENOUGH_FUNDS else PAUSE_KEY
            async with ctx.sessionmaker() as session:
                newly = await SettingsService(session, ctx.config).pause_ordering(reason)
                await session.commit()
            await self._fail(order_id, f"Provider: {exc.message}", "unavailable")
            if newly:
                await ctx.notifier.to_owners(
                    f"⛔ <b>Ordering paused</b>: smmfree replied <code>{exc.message}</code>.\n"
                    + (
                        "Top up your smmfree balance; ordering resumes automatically once the balance is above "
                        "your low-balance threshold (or resume manually in /admin → ⚙️ Settings)."
                        if reason == PAUSE_FUNDS
                        else "Fix SMMFREE_API_KEY in .env and restart the bot, then resume in /admin → ⚙️ Settings."
                    ),
                    key=f"pause:{reason}",
                    cooldown=1800,
                )
            return 30.0
        if code == ProviderErrorCode.INCORRECT_SERVICE:
            async with ctx.sessionmaker() as session:
                order = await session.get(Order, order_id)
                if order is not None:
                    await CatalogService(session).disable_invalid_service(order.shop_service_id)
                await session.commit()
            await self._fail(order_id, f"Provider: {exc.message}", "service")
            ctx.wake("service_sync_now")
            return None
        reason_key = {
            ProviderErrorCode.INCORRECT_LINK: "link",
            ProviderErrorCode.INCORRECT_QUANTITY: "quantity",
        }.get(code, "generic")
        await self._fail(order_id, f"Provider: {exc.message}", reason_key)
        return None


class StatusPollerWorker(Worker):
    """Checks due orders one by one (about once a minute each, backing off for long runners)."""

    name = "status_poller"
    interval = 60.0
    spacing = 1.0

    async def tick(self) -> float | None:
        ctx = self.ctx
        if not ctx.provider.configured:
            return 300.0
        async with ctx.sessionmaker() as session:
            ids = await OrderService(session, ctx.config, ctx.fx).due_for_check()
        for oid in ids:
            async with ctx.sessionmaker() as session:
                service = OrderService(session, ctx.config, ctx.fx)

                order = await session.get(Order, oid)
                if order is None or order.provider_order_id is None:
                    continue
                try:
                    status = await ctx.provider.order_status(order.provider_order_id)
                except ProviderApiError as exc:
                    await service.record_check_error(oid, exc.message)
                    await session.commit()
                    if exc.code == ProviderErrorCode.TOO_MANY_REQUESTS:
                        return 120.0
                    continue
                except ProviderError as exc:
                    await service.record_check_error(oid, f"{type(exc).__name__}: {exc}")
                    await session.commit()
                    continue
                event = await service.apply_status(oid, status)
                await session.commit()
            if event is not None:
                await notify_order_event(ctx, event)
            if self.spacing:
                await asyncio.sleep(self.spacing)
        return None


class ProviderHealthWorker(Worker):
    """Low provider balance alerts and automatic resume after a funds/key pause."""

    name = "provider_health"
    interval = 300.0

    async def tick(self) -> float | None:
        ctx = self.ctx
        if not ctx.provider.configured:
            return 3600.0
        try:
            balance = await ctx.provider.balance()
        except ProviderApiError as exc:
            if exc.code == ProviderErrorCode.INVALID_KEY:
                async with ctx.sessionmaker() as session:
                    newly = await SettingsService(session, ctx.config).pause_ordering(PAUSE_KEY)
                    await session.commit()
                if newly:
                    await ctx.notifier.to_owners(
                        "⛔ <b>smmfree says: Invalid API key.</b> Ordering is paused. Deposits and support still work.",
                        key="pause:provider_key",
                        cooldown=3600,
                    )
            return None
        except ProviderError as exc:
            log.warning("Provider balance check failed: %s", exc)
            return None
        async with ctx.sessionmaker() as session:
            st = SettingsService(session, ctx.config)
            await st.set(
                "provider_balance",
                {"balance": str(balance.balance), "currency": balance.currency, "checked_at": utcnow().isoformat()},
            )
            threshold = await st.low_balance_threshold()
            paused, reason = await st.ordering_paused()
            resumed = False
            if paused and reason in (PAUSE_FUNDS, PAUSE_KEY) and balance.balance >= threshold:
                await st.resume_ordering()
                resumed = True
            await session.commit()
        if resumed:
            await ctx.notifier.to_owners(f"▶️ Ordering resumed automatically (provider balance ₹{balance.balance}).")
        if balance.balance < threshold:
            await ctx.notifier.to_owners(
                f"💸 <b>Low provider balance</b>: ₹{balance.balance} (threshold ₹{threshold}). Top up on smmfree.",
                key="low_balance",
                cooldown=6 * 3600,
            )
        return None
