"""Rendering helpers shared by routers and workers (text + keyboards, no I/O except DB reads)."""

from __future__ import annotations

from decimal import Decimal

from aiogram.types import InlineKeyboardMarkup
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.callbacks import DepCb, MenuCb, MyOrdCb, TkCb
from app.bot.texts import Html, t
from app.bot.utils import kb
from app.config import Settings
from app.db.enums import InvoiceStatus, OrderStatus, TicketStatus
from app.db.models import BalanceLedger, Invoice, Order, User
from app.payments.base import NETWORK_LABELS
from app.services.settings import SettingsService
from app.services.users import UserService
from app.utils.money import fmt_money
from app.utils.text import esc
from app.utils.timeutil import fmt_dt

ORDER_EMOJI = {
    OrderStatus.QUEUED: "⏳",
    OrderStatus.SUBMITTING: "⏳",
    OrderStatus.PROCESSING: "🔄",
    OrderStatus.COMPLETED: "✅",
    OrderStatus.PARTIAL: "⚠️",
    OrderStatus.CANCELED: "❌",
    OrderStatus.FAILED: "❌",
    OrderStatus.UNCERTAIN: "🕵️",
}
TICKET_EMOJI = {TicketStatus.OPEN: "🟢", TicketStatus.CLOSED: "⚪"}
INVOICE_STATUS_TEXT = {
    InvoiceStatus.PENDING: "⏳ pending",
    InvoiceStatus.PAID: "✅ paid",
    InvoiceStatus.EXPIRED: "⌛ expired",
    InvoiceStatus.CANCELED: "❌ canceled",
}


def money(config: Settings, value: Decimal) -> str:
    return fmt_money(value, config.shop_currency)


def order_status_text(status: OrderStatus) -> str:
    return t(f"status_{status.value}")


async def welcome_text(session: AsyncSession, config: Settings, user: User) -> str:
    custom = await SettingsService(session, config).get_str("welcome_text")
    if custom:
        return custom.replace("{name}", esc(user.first_name or user.display_name))
    return t("welcome_default", name=user.first_name or user.display_name)


async def help_text(session: AsyncSession, config: Settings) -> str:
    return await SettingsService(session, config).get_str("help_text") or t("help_default")


async def faq_text(session: AsyncSession, config: Settings) -> str:
    return await SettingsService(session, config).get_str("faq_text") or t("faq_default")


async def help_keyboard(session: AsyncSession, config: Settings) -> InlineKeyboardMarkup:
    rows: list[list[tuple[str, MenuCb | TkCb]]] = [[(t("btn_faq"), MenuCb(a="faq"))]]
    if await SettingsService(session, config).referral_enabled():
        rows.append([(t("btn_referral"), MenuCb(a="ref"))])
    rows.append([(t("btn_support"), TkCb(a="menu"))])
    return kb(*rows)


def balance_view(config: Settings, user: User) -> tuple[str, InlineKeyboardMarkup]:
    text = t(
        "balance",
        balance=money(config, user.balance),
        deposited=money(config, user.total_deposited),
        spent=money(config, user.total_spent),
    )
    markup = kb(
        [(t("btn_add_funds"), DepCb(a="menu"))],
        [(t("btn_deposit_history"), DepCb(a="hist")), (t("btn_orders"), MyOrdCb(a="l"))],
    )
    return text, markup


async def recent_deposits(session: AsyncSession, user_id: int, limit: int = 10) -> list[BalanceLedger]:
    from app.db.enums import LedgerType

    stmt = (
        select(BalanceLedger)
        .where(BalanceLedger.user_id == user_id, BalanceLedger.type == LedgerType.DEPOSIT)
        .order_by(BalanceLedger.id.desc())
        .limit(limit)
    )
    return list((await session.execute(stmt)).scalars().all())


async def deposit_network_for_entry(session: AsyncSession, entry: BalanceLedger) -> str:
    if entry.reference and entry.reference.startswith("invoice:"):
        inv = await session.get(Invoice, int(entry.reference.split(":", 1)[1]))
        if inv is not None:
            return NETWORK_LABELS.get(inv.network, inv.network)
    return "manual"


async def profile_view(session: AsyncSession, config: Settings, user: User) -> tuple[str, InlineKeyboardMarkup]:
    users = UserService(session, config)
    text = t(
        "profile",
        tg_id=user.tg_id,
        name=user.display_name,
        username=f"@{user.username}" if user.username else "—",
        joined=fmt_dt(user.created_at, config.tz),
        balance=money(config, user.balance),
        deposited=money(config, user.total_deposited),
        spent=money(config, user.total_spent),
        orders=await users.order_count(user.id),
    )
    deposits = await recent_deposits(session, user.id)
    if deposits:
        text += t("profile_deposits_header")
        for entry in deposits:
            text += t(
                "profile_deposit_line",
                date=fmt_dt(entry.created_at, config.tz),
                amount=money(config, entry.amount),
                network=await deposit_network_for_entry(session, entry),
            )
    else:
        text += t("profile_no_deposits")
    rows: list[list[tuple[str, MenuCb | DepCb]]] = [[(t("btn_add_funds"), DepCb(a="menu"))]]
    if await SettingsService(session, config).referral_enabled():
        rows.append([(t("btn_referral"), MenuCb(a="ref"))])
    return text, kb(*rows)


def order_detail_view(config: Settings, order: Order) -> tuple[str, InlineKeyboardMarkup]:
    refunded = (
        t("order_refunded_line", amount=money(config, order.refunded_amount)) if order.refunded_amount > 0 else ""
    )
    text = t(
        "order_detail",
        id=order.id,
        name=order.service_name,
        link=order.link,
        quantity=order.quantity,
        charge=money(config, order.charge),
        emoji=ORDER_EMOJI[order.status],
        status=order_status_text(order.status),
        start_count="—" if order.start_count is None else order.start_count,
        remains="—" if order.remains is None else order.remains,
        refunded=Html(refunded),
        date=fmt_dt(order.created_at, config.tz),
    )
    rows: list[list[tuple[str, MyOrdCb]]] = [[(t("btn_refresh"), MyOrdCb(a="r", id=order.id))]]
    if order.status in (OrderStatus.PROCESSING, OrderStatus.COMPLETED, OrderStatus.PARTIAL):
        rows.append(
            [
                (t("btn_refill"), MyOrdCb(a="rf", id=order.id)),
                (t("btn_cancel_req"), MyOrdCb(a="cn", id=order.id)),
            ]
        )
    rows.append([(t("btn_back"), MyOrdCb(a="l"))])
    return text, kb(*rows)
