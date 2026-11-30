"""Per-network payment watcher: persisted cursor, fast/slow cadence, backoff, failure alerts."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.texts import Html, t
from app.context import AppContext
from app.db.enums import TransferStatus
from app.db.models import WatcherState
from app.payments.base import NETWORK_LABELS, IncomingTransfer, NetworkConfigError, PaymentNetwork
from app.payments.invoices import InvoiceService
from app.payments.matcher import REASON_TEXT
from app.payments.processor import PaymentProcessor, ProcessOutcome
from app.utils.money import fmt_crypto, fmt_money
from app.utils.timeutil import utcnow
from app.workers.base import Worker

log = logging.getLogger(__name__)

FAST_INTERVAL = 25.0
SLOW_INTERVAL = 300.0
ALERT_AFTER = timedelta(minutes=15)


async def notify_outcome(
    ctx: AppContext, network: PaymentNetwork, transfer: IncomingTransfer, outcome: ProcessOutcome
) -> None:
    cur = ctx.config.shop_currency
    label = NETWORK_LABELS.get(network.name, network.name)
    if outcome.status in (TransferStatus.MATCHED, TransferStatus.MANUALLY_CREDITED) and outcome.user_tg_id:
        if outcome.invoice_code:
            text = t(
                "invoice_paid",
                code=outcome.invoice_code,
                amount=fmt_money(outcome.credited, cur),
                balance=fmt_money(outcome.balance_after or Decimal(0), cur),
            )
        else:
            text = t(
                "deposit_manual_credit",
                amount=fmt_money(outcome.credited, cur),
                balance=fmt_money(outcome.balance_after or Decimal(0), cur),
            )
        await ctx.notifier.to_user(outcome.user_tg_id, text)
        await ctx.notifier.to_log(
            t(
                "log_deposit",
                amount=fmt_money(outcome.credited, cur),
                network=label,
                crypto=fmt_crypto(transfer.amount),
                asset=network.asset,
                tg_id=outcome.user_tg_id,
                invoice=f" · {outcome.invoice_code}" if outcome.invoice_code else "",
            ),
            kind="deposits",
        )
        if outcome.referrer_tg_id and outcome.referral_amount > 0:
            await ctx.notifier.to_user(
                outcome.referrer_tg_id,
                t(
                    "referral_bonus_received",
                    amount=fmt_money(outcome.referral_amount, cur),
                    balance=fmt_money(outcome.referrer_balance or Decimal(0), cur),
                ),
            )
    elif outcome.status == TransferStatus.UNMATCHED:
        reason = REASON_TEXT.get(outcome.reason, str(outcome.reason)) if outcome.reason else "unmatched"
        comment = Html(t("log_unmatched_comment", comment=transfer.comment)) if transfer.comment else ""
        await ctx.notifier.to_log(
            t(
                "log_unmatched",
                id=outcome.transfer_id,
                crypto=fmt_crypto(transfer.amount),
                asset=network.asset,
                network=label,
                reason=reason,
                comment=comment,
            ),
            kind="deposits",
        )


class PaymentWatcher(Worker):
    def __init__(self, ctx: AppContext, network: PaymentNetwork) -> None:
        super().__init__(ctx)
        self.network = network
        self.name = f"watcher_{network.name}"
        self.interval = FAST_INTERVAL
        self._run_lock = asyncio.Lock()
        self.failures = 0

    async def _state(self, session: AsyncSession) -> WatcherState:
        state = await session.get(WatcherState, self.network.name)
        if state is None:
            state = WatcherState(network=self.network.name)
            session.add(state)
            await session.flush()
        return state

    async def run_once(self) -> list[ProcessOutcome]:
        """Fetch new transfers and credit them. Serialized so 'I've paid' and the loop never overlap."""
        ctx = self.ctx
        async with self._run_lock:
            async with ctx.sessionmaker() as session:
                cursor = (await self._state(session)).cursor
                await session.commit()
            result = await self.network.fetch_incoming(cursor)
            outcomes: list[ProcessOutcome] = []
            for transfer in result.transfers:
                async with ctx.sessionmaker() as session:
                    outcome = await PaymentProcessor(session, ctx.config, ctx.fx, ctx.prices).process(
                        self.network, transfer
                    )
                    await session.commit()
                if outcome is not None:
                    outcomes.append(outcome)
                    await notify_outcome(ctx, self.network, transfer, outcome)
            async with ctx.sessionmaker() as session:
                state = await self._state(session)
                state.cursor = result.cursor
                state.last_success_at = utcnow()
                state.last_error = None
                state.failing_since = None
                state.alerted = False
                await session.commit()
            return outcomes

    async def _record_failure(self, error: Exception) -> None:
        ctx = self.ctx
        now = utcnow()
        async with ctx.sessionmaker() as session:
            state = await self._state(session)
            state.last_error = f"{type(error).__name__}: {error}"[:1000]
            if state.failing_since is None:
                state.failing_since = now
            should_alert = not state.alerted and now - state.failing_since >= ALERT_AFTER
            if should_alert:
                state.alerted = True
            await session.commit()
        if should_alert:
            await ctx.notifier.to_owners(
                t("alert_watcher_down", network=self.network.label, error=str(error)[:300]),
                key=f"watcher_down:{self.network.name}",
                cooldown=3600,
            )

    async def has_active_invoices(self) -> bool:
        async with self.ctx.sessionmaker() as session:
            return await InvoiceService(session, self.ctx.config, self.ctx.fx, self.ctx.prices).has_active(
                self.network.name
            )

    async def tick(self) -> float | None:
        try:
            if self.network.name in self.ctx.network_issues:
                # The start-up check failed earlier (dependency down): verify again before enabling.
                try:
                    await self.network.startup_check()
                except NetworkConfigError as exc:
                    log.error("%s disabled permanently: %s", self.network.name, exc)
                    self.ctx.networks.pop(self.network.name, None)
                    self.ctx.network_issues[self.network.name] = str(exc)
                    return 3600.0
                self.ctx.network_issues.pop(self.network.name, None)
            await self.run_once()
            self.failures = 0
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.failures += 1
            log.warning("%s failed (%d): %s", self.name, self.failures, exc)
            await self._record_failure(exc)
            return min(FAST_INTERVAL * (2 ** min(self.failures, 4)), SLOW_INTERVAL)
        return FAST_INTERVAL if await self.has_active_invoices() else SLOW_INTERVAL


class InvoiceExpiryWorker(Worker):
    name = "invoice_expiry"
    interval = 60.0

    async def tick(self) -> float | None:
        ctx = self.ctx
        async with ctx.sessionmaker() as session:
            expired = await InvoiceService(session, ctx.config, ctx.fx, ctx.prices).expire_due()
            pairs = []
            for inv in expired:
                from app.db.models import User

                user = await session.get(User, inv.user_id)
                if user is not None:
                    pairs.append((user.tg_id, inv.code))
            await session.commit()
        for tg_id, code in pairs:
            await ctx.notifier.to_user(tg_id, t("invoice_expired_notice", code=code))
        return None
