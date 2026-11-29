"""Invoices: creation with unique amounts (USDT) or comment codes (TON), cancel, expiry."""

from __future__ import annotations

import secrets
import zlib
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.enums import InvoiceStatus
from app.db.models import Invoice, User
from app.payments.base import MatchMethod, PaymentNetwork
from app.services.fx import CryptoPriceService, FxService
from app.services.settings import SettingsService
from app.utils.money import CENT, round_up
from app.utils.timeutil import utcnow

RESERVE_GRACE = timedelta(minutes=15)
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
MAX_DEPOSIT = Decimal(100000)
MAX_WIDENINGS = 20


class InvoiceError(Exception):
    pass


class AmountOutOfRangeError(InvoiceError):
    def __init__(self, minimum: Decimal, maximum: Decimal) -> None:
        super().__init__("amount out of range")
        self.minimum = minimum
        self.maximum = maximum


class NoFreeAmountError(InvoiceError):
    pass


def generate_code() -> str:
    return "INV-" + "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))


def allocate_unique_amount(base: Decimal, taken: set[Decimal]) -> Decimal:
    """base + a random free cents offset (0.01–0.99); widen by 1.00 steps when all are taken."""
    base = base.quantize(CENT)
    for widening in range(MAX_WIDENINGS):
        low = widening * 100 + 1
        candidates = [base + Decimal(c) / 100 for c in range(low, low + 99)]
        free = [c for c in candidates if c not in taken]
        if free:
            return secrets.choice(free)
    raise NoFreeAmountError("no free amount slot")


def _lock_key(network: str) -> int:
    return zlib.crc32(f"invoice-alloc:{network}".encode()) & 0x7FFFFFFF


class InvoiceService:
    def __init__(self, session: AsyncSession, config: Settings, fx: FxService, prices: CryptoPriceService) -> None:
        self.session = session
        self.config = config
        self.fx = fx
        self.prices = prices
        self.settings = SettingsService(session, config)

    async def limits(self) -> tuple[Decimal, Decimal]:
        return await self.settings.min_deposit(), MAX_DEPOSIT

    async def create(
        self, user: User, network: PaymentNetwork, requested: Decimal, now: datetime | None = None
    ) -> Invoice:
        now = now or utcnow()
        minimum, maximum = await self.limits()
        requested = requested.quantize(CENT)
        if requested < minimum or requested > maximum:
            raise AmountOutOfRangeError(minimum, maximum)
        rate = await self.prices.rate_in_shop(self.session, self.fx, network.asset)
        lifetime = timedelta(minutes=await self.settings.invoice_expiry_minutes())

        # One pending invoice per user per network: cancel the old one (its slot stays reserved).
        await self.session.execute(
            update(Invoice)
            .where(Invoice.user_id == user.id, Invoice.network == network.name, Invoice.status == InvoiceStatus.PENDING)
            .values(status=InvoiceStatus.CANCELED, canceled_at=now)
        )

        base = round_up(requested / rate, CENT)
        comment: str | None = None
        code = await self._unique_code()
        if network.match_method == MatchMethod.UNIQUE_AMOUNT:
            await self.session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _lock_key(network.name)})
            taken_rows = await self.session.execute(
                select(Invoice.amount).where(
                    Invoice.network == network.name,
                    Invoice.reserved_until > now,
                    Invoice.status != InvoiceStatus.PAID,
                )
            )
            taken = {Decimal(a).quantize(CENT) for a in taken_rows.scalars().all()}
            amount = allocate_unique_amount(base, taken)
        else:
            amount = base
            comment = code
        expires = now + lifetime
        invoice = Invoice(
            code=code,
            user_id=user.id,
            network=network.name,
            currency=self.config.shop_currency,
            requested_amount=requested,
            amount=amount,
            rate=rate,
            address=network.address,
            comment=comment,
            status=InvoiceStatus.PENDING,
            expires_at=expires,
            reserved_until=expires + RESERVE_GRACE,
            created_at=now,
        )
        self.session.add(invoice)
        await self.session.flush()
        return invoice

    async def _unique_code(self) -> str:
        for _ in range(20):
            code = generate_code()
            exists = await self.session.scalar(select(func.count(Invoice.id)).where(Invoice.code == code))
            if not exists:
                return code
        raise InvoiceError("could not generate a unique invoice code")

    async def get_for_user(self, user_id: int, invoice_id: int) -> Invoice | None:
        inv = await self.session.get(Invoice, invoice_id)
        return inv if inv is not None and inv.user_id == user_id else None

    async def find_by_code(self, code: str, user_id: int | None = None) -> Invoice | None:
        stmt = select(Invoice).where(func.upper(Invoice.code) == code.strip().upper())
        if user_id is not None:
            stmt = stmt.where(Invoice.user_id == user_id)
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def cancel(self, invoice: Invoice) -> bool:
        if invoice.status != InvoiceStatus.PENDING:
            return False
        invoice.status = InvoiceStatus.CANCELED
        invoice.canceled_at = utcnow()
        await self.session.flush()
        return True

    async def expire_due(self, now: datetime | None = None) -> list[Invoice]:
        now = now or utcnow()
        rows = await self.session.execute(
            update(Invoice)
            .where(Invoice.status == InvoiceStatus.PENDING, Invoice.expires_at < now)
            .values(status=InvoiceStatus.EXPIRED)
            .returning(Invoice)
        )
        return list(rows.scalars().all())

    async def has_active(self, network: str, now: datetime | None = None) -> bool:
        now = now or utcnow()
        count = await self.session.scalar(
            select(func.count(Invoice.id)).where(
                Invoice.network == network,
                Invoice.status != InvoiceStatus.PAID,
                Invoice.reserved_until > now,
            )
        )
        if count:
            return True
        # TON invoices can be paid after expiry; keep watching pending ones closely.
        pending = await self.session.scalar(
            select(func.count(Invoice.id)).where(Invoice.network == network, Invoice.status == InvoiceStatus.PENDING)
        )
        return bool(pending)

    async def recent_for_user(self, user_id: int, limit: int = 10) -> list[Invoice]:
        rows = await self.session.execute(
            select(Invoice).where(Invoice.user_id == user_id).order_by(Invoice.id.desc()).limit(limit)
        )
        return list(rows.scalars().all())
