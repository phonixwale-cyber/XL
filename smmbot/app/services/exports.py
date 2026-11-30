"""CSV exports (users, orders, deposits, ledger) sent to staff as documents."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.enums import LedgerType
from app.db.models import BalanceLedger, Invoice, Order, User

EXPORT_KINDS = ("users", "orders", "deposits", "ledger")


def _csv(header: Sequence[str], rows: Iterable[Sequence[object]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(header)
    for row in rows:
        writer.writerow(["" if v is None else _safe(v) for v in row])
    return buf.getvalue().encode("utf-8-sig")


def _safe(value: object) -> str:
    text = str(value)
    # Neutralize spreadsheet formula injection from user-controlled strings.
    if text[:1] in ("=", "+", "-", "@") and not _is_number(text):
        return "'" + text
    return text


def _is_number(text: str) -> bool:
    try:
        float(text)
    except ValueError:
        return False
    return True


async def export_users(session: AsyncSession) -> bytes:
    users = (await session.execute(select(User).order_by(User.id))).scalars().all()
    return _csv(
        [
            "id",
            "tg_id",
            "username",
            "first_name",
            "last_name",
            "role",
            "balance",
            "total_deposited",
            "total_spent",
            "is_banned",
            "ban_reason",
            "bot_blocked",
            "referrer_id",
            "created_at",
            "last_seen_at",
        ],
        (
            [
                u.id,
                u.tg_id,
                u.username,
                u.first_name,
                u.last_name,
                u.role.value,
                u.balance,
                u.total_deposited,
                u.total_spent,
                u.is_banned,
                u.ban_reason,
                u.bot_blocked,
                u.referrer_id,
                u.created_at.isoformat(),
                u.last_seen_at.isoformat(),
            ]
            for u in users
        ),
    )


async def export_orders(session: AsyncSession) -> bytes:
    orders = (await session.execute(select(Order).order_by(Order.id))).scalars().all()
    return _csv(
        [
            "id",
            "user_id",
            "service_id",
            "service_name",
            "link",
            "quantity",
            "currency",
            "price_per_1000",
            "charge",
            "refunded",
            "status",
            "provider_order_id",
            "provider_charge_inr",
            "fx_rate",
            "cost",
            "profit",
            "start_count",
            "remains",
            "created_at",
            "finished_at",
        ],
        (
            [
                o.id,
                o.user_id,
                o.shop_service_id,
                o.service_name,
                o.link,
                o.quantity,
                o.currency,
                o.price_per_1000,
                o.charge,
                o.refunded_amount,
                o.status.value,
                o.provider_order_id,
                o.provider_charge,
                o.fx_rate,
                o.cost,
                o.profit,
                o.start_count,
                o.remains,
                o.created_at.isoformat(),
                o.finished_at.isoformat() if o.finished_at else None,
            ]
            for o in orders
        ),
    )


async def export_deposits(session: AsyncSession) -> bytes:
    rows = (
        await session.execute(
            select(BalanceLedger, User.tg_id)
            .join(User, User.id == BalanceLedger.user_id)
            .where(BalanceLedger.type == LedgerType.DEPOSIT)
            .order_by(BalanceLedger.id)
        )
    ).all()
    invoices = {inv.id: inv for inv in (await session.execute(select(Invoice))).scalars().all()}

    def network(ref: str | None) -> tuple[str | None, str | None]:
        if ref and ref.startswith("invoice:"):
            inv = invoices.get(int(ref.split(":", 1)[1]))
            if inv:
                return inv.network, inv.code
        return None, None

    return _csv(
        [
            "ledger_id",
            "user_id",
            "tg_id",
            "amount",
            "balance_after",
            "network",
            "invoice",
            "reference",
            "actor_id",
            "comment",
            "created_at",
        ],
        (
            [
                e.id,
                e.user_id,
                tg,
                e.amount,
                e.balance_after,
                *network(e.reference),
                e.reference,
                e.actor_id,
                e.comment,
                e.created_at.isoformat(),
            ]
            for e, tg in rows
        ),
    )


async def export_ledger(session: AsyncSession) -> bytes:
    rows = (await session.execute(select(BalanceLedger).order_by(BalanceLedger.id))).scalars().all()
    return _csv(
        ["id", "user_id", "amount", "balance_after", "type", "reference", "actor_id", "comment", "created_at"],
        (
            [
                e.id,
                e.user_id,
                e.amount,
                e.balance_after,
                e.type.value,
                e.reference,
                e.actor_id,
                e.comment,
                e.created_at.isoformat(),
            ]
            for e in rows
        ),
    )


async def export(session: AsyncSession, kind: str) -> bytes:
    if kind == "users":
        return await export_users(session)
    if kind == "orders":
        return await export_orders(session)
    if kind == "deposits":
        return await export_deposits(session)
    if kind == "ledger":
        return await export_ledger(session)
    raise ValueError(f"unknown export {kind}")
