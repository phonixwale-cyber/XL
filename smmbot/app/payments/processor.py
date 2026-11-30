"""Crediting: record a transfer (unique key = no double credit), match, credit — one transaction."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.enums import InvoiceStatus, LedgerType, TransferStatus
from app.db.models import ChainTransfer, Invoice, User
from app.payments.base import IncomingTransfer, MatchMethod, PaymentNetwork
from app.payments.matcher import (
    InvoiceCandidate,
    MatchReason,
    comment_credit_rate,
    credit_value,
    match_comment,
    match_unique_amount,
    normalize_comment,
)
from app.services.fx import CryptoPriceService, FxService, PriceUnavailableError
from app.services.settings import SettingsService
from app.services.users import referral_bonus
from app.services.wallet import WalletService
from app.utils.timeutil import utcnow

log = logging.getLogger(__name__)


class CreditError(Exception):
    pass


@dataclass(slots=True)
class ProcessOutcome:
    transfer_id: int
    status: TransferStatus
    reason: MatchReason | None = None
    invoice_id: int | None = None
    invoice_code: str | None = None
    user_id: int | None = None
    user_tg_id: int | None = None
    credited: Decimal = Decimal(0)
    balance_after: Decimal | None = None
    referrer_tg_id: int | None = None
    referral_amount: Decimal = Decimal(0)
    referrer_balance: Decimal | None = None


def _candidate(inv: Invoice) -> InvoiceCandidate:
    return InvoiceCandidate(
        id=inv.id,
        user_id=inv.user_id,
        amount=inv.amount,
        status=inv.status,
        created_at=inv.created_at,
        expires_at=inv.expires_at,
        reserved_until=inv.reserved_until,
        rate=inv.rate,
        comment=inv.comment,
    )


class PaymentProcessor:
    def __init__(self, session: AsyncSession, config: Settings, fx: FxService, prices: CryptoPriceService) -> None:
        self.session = session
        self.config = config
        self.fx = fx
        self.prices = prices
        self.wallet = WalletService(session)

    async def _insert_transfer(self, transfer: IncomingTransfer, status: TransferStatus) -> int | None:
        stmt = (
            insert(ChainTransfer)
            .values(
                network=transfer.network,
                tx_id=transfer.tx_id,
                sub_index=transfer.sub_index,
                from_address=transfer.from_address,
                to_address=transfer.to_address,
                token_contract=transfer.token_contract,
                amount=transfer.amount,
                block_time=transfer.block_time,
                comment=transfer.comment[:256] if transfer.comment else None,
                status=status,
                raw=transfer.raw,
            )
            .on_conflict_do_nothing(constraint="uq_chain_transfers_network_tx_sub")
            .returning(ChainTransfer.id)
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def process(self, network: PaymentNetwork, transfer: IncomingTransfer) -> ProcessOutcome | None:
        """Returns None when this exact transfer was already recorded (duplicate)."""
        transfer_id = await self._insert_transfer(transfer, TransferStatus.UNMATCHED)
        if transfer_id is None:
            return None
        row = await self.session.get(ChainTransfer, transfer_id)
        assert row is not None
        to_ours = network.is_our_address(transfer.to_address)
        rate: Decimal | None = None
        if network.match_method == MatchMethod.UNIQUE_AMOUNT:
            inv_rows = (
                (
                    await self.session.execute(
                        select(Invoice)
                        .where(Invoice.network == network.name, Invoice.amount == transfer.amount)
                        .with_for_update()
                    )
                )
                .scalars()
                .all()
            )
            cand, reason = match_unique_amount(
                transfer,
                [_candidate(i) for i in inv_rows],
                to_our_address=to_ours,
                expected_contract=network.contract,
            )
            if cand is not None:
                rate = cand.rate
        else:
            code = normalize_comment(transfer.comment)
            inv = None
            if code:
                inv = (
                    await self.session.execute(
                        select(Invoice).where(Invoice.network == network.name, Invoice.code == code).with_for_update()
                    )
                ).scalar_one_or_none()
            cand, reason = match_comment(transfer, _candidate(inv) if inv else None, to_our_address=to_ours)
            if cand is not None:
                current = None
                if transfer.block_time > cand.expires_at:
                    try:
                        current = await self.prices.rate_in_shop(self.session, self.fx, network.asset)
                    except PriceUnavailableError:
                        current = None
                rate = comment_credit_rate(cand, transfer.block_time, current)
                if rate is None:
                    cand, reason = None, MatchReason.RATE_UNAVAILABLE

        if cand is None or rate is None:
            row.status = TransferStatus.UNMATCHED
            row.reason = reason.value
            row.processed_at = utcnow()
            await self.session.flush()
            return ProcessOutcome(transfer_id, TransferStatus.UNMATCHED, reason=reason)

        invoice = await self.session.get(Invoice, cand.id)
        assert invoice is not None
        amount = credit_value(transfer.amount, rate)
        return await self._credit(row, invoice, amount, TransferStatus.MATCHED, actor_id=None)

    async def _credit(
        self,
        row: ChainTransfer,
        invoice: Invoice | None,
        amount: Decimal,
        status: TransferStatus,
        *,
        actor_id: int | None,
        user_id: int | None = None,
    ) -> ProcessOutcome:
        if amount <= 0:
            raise CreditError("credit amount must be positive")
        if invoice is not None:
            updated = (
                await self.session.execute(
                    update(Invoice)
                    .where(Invoice.id == invoice.id, Invoice.status != InvoiceStatus.PAID)
                    .values(
                        status=InvoiceStatus.PAID,
                        paid_at=utcnow(),
                        paid_transfer_id=row.id,
                        credited_amount=amount,
                    )
                    .returning(Invoice.id)
                )
            ).scalar_one_or_none()
            if updated is None and status == TransferStatus.MATCHED:
                row.status = TransferStatus.UNMATCHED
                row.reason = MatchReason.ALREADY_PAID.value
                row.processed_at = utcnow()
                await self.session.flush()
                return ProcessOutcome(row.id, TransferStatus.UNMATCHED, reason=MatchReason.ALREADY_PAID)
            user_id = invoice.user_id
        assert user_id is not None
        reference = f"invoice:{invoice.id}" if invoice is not None else f"transfer:{row.id}"
        result = await self.wallet.credit(
            user_id,
            amount,
            LedgerType.DEPOSIT,
            reference=reference,
            actor_id=actor_id,
            idempotency_key=f"deposit:transfer:{row.id}",
            comment=f"{row.network} {row.tx_id[:20]}",
        )
        if result is None:
            raise CreditError("this transfer was already credited")
        row.status = status
        row.reason = None
        row.invoice_id = invoice.id if invoice is not None else row.invoice_id
        row.user_id = user_id
        row.credited_amount = amount
        row.actor_id = actor_id
        row.processed_at = utcnow()
        user = await self.session.get(User, user_id)
        assert user is not None
        outcome = ProcessOutcome(
            row.id,
            status,
            invoice_id=invoice.id if invoice else None,
            invoice_code=invoice.code if invoice else None,
            user_id=user_id,
            user_tg_id=user.tg_id,
            credited=amount,
            balance_after=result.balance_after,
        )
        await self._referral(user, amount, row.id, outcome)
        await self.session.flush()
        return outcome

    async def _referral(self, user: User, amount: Decimal, transfer_id: int, outcome: ProcessOutcome) -> None:
        if user.referrer_id is None:
            return
        st = SettingsService(self.session, self.config)
        if not await st.referral_enabled():
            return
        bonus = referral_bonus(amount, await st.referral_percent())
        if bonus <= 0:
            return
        res = await self.wallet.credit(
            user.referrer_id,
            bonus,
            LedgerType.REFERRAL_BONUS,
            reference=f"transfer:{transfer_id}",
            idempotency_key=f"ref:transfer:{transfer_id}",
            comment=f"Referral bonus from user {user.tg_id}",
        )
        if res is not None:
            referrer = await self.session.get(User, user.referrer_id)
            outcome.referrer_tg_id = referrer.tg_id if referrer else None
            outcome.referral_amount = bonus
            outcome.referrer_balance = res.balance_after

    async def manual_credit(
        self, transfer_id: int, user: User, amount: Decimal, actor_id: int, invoice: Invoice | None = None
    ) -> ProcessOutcome:
        """Credit an unmatched transfer to a user (staff action). Never credits a transfer twice."""
        row = (
            await self.session.execute(select(ChainTransfer).where(ChainTransfer.id == transfer_id).with_for_update())
        ).scalar_one_or_none()
        if row is None:
            raise CreditError("transfer not found")
        if row.status in (TransferStatus.MATCHED, TransferStatus.MANUALLY_CREDITED):
            raise CreditError("this transfer was already credited")
        if invoice is not None and invoice.user_id != user.id:
            invoice = None
        if invoice is not None and invoice.status == InvoiceStatus.PAID:
            invoice = None
        return await self._credit(
            row, invoice, amount, TransferStatus.MANUALLY_CREDITED, actor_id=actor_id, user_id=user.id
        )

    async def credit_verified(
        self, transfer: IncomingTransfer, user: User, amount: Decimal, actor_id: int, invoice: Invoice | None
    ) -> ProcessOutcome:
        """Approve a transfer found by tx-hash verification (records it first if never seen)."""
        transfer_id = await self._insert_transfer(transfer, TransferStatus.UNMATCHED)
        if transfer_id is None:
            existing = (
                await self.session.execute(
                    select(ChainTransfer.id).where(
                        ChainTransfer.network == transfer.network,
                        ChainTransfer.tx_id == transfer.tx_id,
                        ChainTransfer.sub_index == transfer.sub_index,
                    )
                )
            ).scalar_one()
            transfer_id = existing
        return await self.manual_credit(transfer_id, user, amount, actor_id, invoice)

    async def ignore(self, transfer_id: int, actor_id: int) -> bool:
        row = await self.session.get(ChainTransfer, transfer_id)
        if row is None or row.status != TransferStatus.UNMATCHED:
            return False
        row.status = TransferStatus.IGNORED
        row.actor_id = actor_id
        row.processed_at = utcnow()
        await self.session.flush()
        return True

    async def existing_status(self, transfer: IncomingTransfer) -> TransferStatus | None:
        return await self.session.scalar(
            select(ChainTransfer.status).where(
                ChainTransfer.network == transfer.network,
                ChainTransfer.tx_id == transfer.tx_id,
                ChainTransfer.sub_index == transfer.sub_index,
            )
        )
