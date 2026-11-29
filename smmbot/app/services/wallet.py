"""Wallet: the ONLY place balances change. Every change writes a ledger row.

Invariant: users.balance == SUM(balance_ledger.amount) for every user.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.enums import LedgerType
from app.db.models import BalanceLedger, User

CREDIT_TYPES = {
    LedgerType.DEPOSIT,
    LedgerType.REFUND,
    LedgerType.PARTIAL_REFUND,
    LedgerType.ADMIN_CREDIT,
    LedgerType.REFERRAL_BONUS,
}
DEBIT_TYPES = {LedgerType.ORDER_CHARGE, LedgerType.ADMIN_DEBIT}


class WalletError(Exception):
    pass


class InsufficientFundsError(WalletError):
    def __init__(self, balance: Decimal, required: Decimal) -> None:
        super().__init__(f"balance {balance} < required {required}")
        self.balance = balance
        self.required = required

    @property
    def shortfall(self) -> Decimal:
        return self.required - self.balance


@dataclass(frozen=True, slots=True)
class LedgerResult:
    entry_id: int
    balance_after: Decimal


@dataclass(frozen=True, slots=True)
class LedgerMismatch:
    user_id: int
    tg_id: int
    balance: Decimal
    ledger_sum: Decimal


class WalletService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def credit(
        self,
        user_id: int,
        amount: Decimal,
        type_: LedgerType,
        *,
        reference: str | None = None,
        actor_id: int | None = None,
        comment: str | None = None,
        idempotency_key: str | None = None,
    ) -> LedgerResult | None:
        """Add funds. Returns None if ``idempotency_key`` was already applied."""
        if type_ not in CREDIT_TYPES:
            raise WalletError(f"{type_} is not a credit type")
        if amount <= 0:
            raise WalletError("credit amount must be positive")
        entry_id = await self._insert_entry(user_id, amount, type_, reference, actor_id, comment, idempotency_key)
        if entry_id is None:
            return None
        values: dict[str, object] = {"balance": User.balance + amount}
        if type_ == LedgerType.DEPOSIT:
            values["total_deposited"] = User.total_deposited + amount
        elif type_ in (LedgerType.REFUND, LedgerType.PARTIAL_REFUND):
            values["total_spent"] = func.greatest(User.total_spent - amount, 0)
        new_balance = (
            await self.session.execute(update(User).where(User.id == user_id).values(**values).returning(User.balance))
        ).scalar_one_or_none()
        if new_balance is None:
            raise WalletError(f"user {user_id} not found")
        await self._set_balance_after(entry_id, new_balance)
        return LedgerResult(entry_id, new_balance)

    async def debit(
        self,
        user_id: int,
        amount: Decimal,
        type_: LedgerType,
        *,
        reference: str | None = None,
        actor_id: int | None = None,
        comment: str | None = None,
        idempotency_key: str | None = None,
    ) -> LedgerResult:
        """Atomically subtract funds; raises InsufficientFundsError if balance is too low."""
        if type_ not in DEBIT_TYPES:
            raise WalletError(f"{type_} is not a debit type")
        if amount <= 0:
            raise WalletError("debit amount must be positive")
        values: dict[str, object] = {"balance": User.balance - amount}
        if type_ == LedgerType.ORDER_CHARGE:
            values["total_spent"] = User.total_spent + amount
        new_balance = (
            await self.session.execute(
                update(User).where(User.id == user_id, User.balance >= amount).values(**values).returning(User.balance)
            )
        ).scalar_one_or_none()
        if new_balance is None:
            current = await self.session.scalar(select(User.balance).where(User.id == user_id))
            if current is None:
                raise WalletError(f"user {user_id} not found")
            raise InsufficientFundsError(current, amount)
        entry_id = await self._insert_entry(user_id, -amount, type_, reference, actor_id, comment, idempotency_key)
        if entry_id is None:
            raise WalletError(f"duplicate debit {idempotency_key}")
        await self._set_balance_after(entry_id, new_balance)
        return LedgerResult(entry_id, new_balance)

    async def _insert_entry(
        self,
        user_id: int,
        amount: Decimal,
        type_: LedgerType,
        reference: str | None,
        actor_id: int | None,
        comment: str | None,
        idempotency_key: str | None,
    ) -> int | None:
        stmt = insert(BalanceLedger).values(
            user_id=user_id,
            amount=amount,
            balance_after=Decimal(0),
            type=type_,
            reference=reference[:64] if reference else None,
            actor_id=actor_id,
            comment=comment[:500] if comment else None,
            idempotency_key=idempotency_key,
        )
        if idempotency_key:
            stmt = stmt.on_conflict_do_nothing(index_elements=[BalanceLedger.idempotency_key])
        return (await self.session.execute(stmt.returning(BalanceLedger.id))).scalar_one_or_none()

    async def _set_balance_after(self, entry_id: int, balance: Decimal) -> None:
        await self.session.execute(
            update(BalanceLedger).where(BalanceLedger.id == entry_id).values(balance_after=balance)
        )

    async def ledger_sum(self, user_id: int) -> Decimal:
        value = await self.session.scalar(
            select(func.coalesce(func.sum(BalanceLedger.amount), 0)).where(BalanceLedger.user_id == user_id)
        )
        return Decimal(value or 0)

    async def audit(self) -> list[LedgerMismatch]:
        rows = await self.session.execute(
            text(
                """
                SELECT u.id, u.tg_id, u.balance, COALESCE(l.total, 0) AS ledger_sum
                FROM users u
                LEFT JOIN (SELECT user_id, SUM(amount) AS total FROM balance_ledger GROUP BY user_id) l
                  ON l.user_id = u.id
                WHERE u.balance <> COALESCE(l.total, 0)
                ORDER BY u.id
                """
            )
        )
        return [LedgerMismatch(r.id, r.tg_id, Decimal(r.balance), Decimal(r.ledger_sum)) for r in rows]
