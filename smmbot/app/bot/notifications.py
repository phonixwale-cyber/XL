"""User/staff notifications for order events and tickets (used by workers and handlers)."""

from __future__ import annotations

import logging

from aiogram.types import InlineKeyboardMarkup, Message

from app.bot.callbacks import StTkCb, TkCb
from app.bot.texts import Html, t
from app.bot.utils import kb
from app.context import AppContext
from app.db.models import Order, Ticket, User
from app.services.orders import OrderEvent
from app.services.support import SupportService
from app.utils.money import fmt_money
from app.utils.text import esc, truncate

log = logging.getLogger(__name__)

FAIL_REASON_KEYS = {
    "link": "fail_reason_link",
    "quantity": "fail_reason_quantity",
    "service": "fail_reason_service",
    "unavailable": "fail_reason_unavailable",
    "timeout": "fail_reason_timeout",
}


async def notify_order_event(ctx: AppContext, event: OrderEvent) -> None:
    async with ctx.sessionmaker() as session:
        order = await session.get(Order, event.order_id)
        user = await session.get(User, event.user_id)
    if order is None or user is None:
        return
    cur = ctx.config.shop_currency
    if event.kind == "completed":
        text = t("notify_order_completed", id=order.id, name=order.service_name, quantity=order.quantity)
    elif event.kind == "partial":
        text = t(
            "notify_order_partial",
            id=order.id,
            name=order.service_name,
            remains=order.remains if order.remains is not None else "?",
            refund=fmt_money(event.refund, cur),
            balance=fmt_money(user.balance, cur),
        )
    elif event.kind == "canceled":
        text = t(
            "notify_order_canceled",
            id=order.id,
            name=order.service_name,
            refund=fmt_money(event.refund, cur),
            balance=fmt_money(user.balance, cur),
        )
    elif event.kind == "failed":
        reason_key = FAIL_REASON_KEYS.get(event.detail or "", "fail_reason_generic")
        text = t(
            "notify_order_failed",
            id=order.id,
            reason=t(reason_key),
            refund=fmt_money(event.refund, cur),
            balance=fmt_money(user.balance, cur),
        )
    elif event.kind == "uncertain":
        await ctx.notifier.to_owners(
            f"🕵️ <b>Order #{order.id} is uncertain</b>\n{esc(event.detail or '')}\n"
            "The request may have reached smmfree. Check the provider panel, then resolve it in "
            "/admin → 📦 Orders → ⚠️ Uncertain.",
        )
        await ctx.notifier.to_log(f"🕵️ Order #{order.id} marked uncertain: {esc(event.detail or '')}")
        return
    elif event.kind == "unknown_stale":
        await ctx.notifier.to_owners(
            f"❓ <b>Order #{order.id}</b> has had an unknown provider status "
            f"(<code>{esc(event.detail or '')}</code>) for 3 days. Please check it on smmfree.",
            key=f"unknown:{order.id}",
            cooldown=7 * 86400,
        )
        return
    else:
        return
    await ctx.notifier.to_user(user.tg_id, text)


def open_ticket_url(ctx: AppContext, ticket_id: int) -> str:
    return f"https://t.me/{ctx.bot_username}?start=ticket_{ticket_id}"


def _message_preview(text: str | None, media_type: str | None) -> str:
    parts = []
    if media_type:
        parts.append(t(f"ticket_media_{media_type}") if media_type in ("photo", "document") else f"[{media_type}]")
    if text:
        parts.append(esc(truncate(text, 1500)))
    return " ".join(parts) or "—"


async def notify_new_ticket(
    ctx: AppContext, ticket: Ticket, user: User, text: str | None, media_type: str | None
) -> None:
    async with ctx.sessionmaker() as session:
        from app.services.settings import SettingsService

        if not await SettingsService(session, ctx.config).notify_enabled("tickets"):
            return
    body = t(
        "staff_new_ticket",
        id=ticket.id,
        category=t(f"ticket_cat_{ticket.category.value}"),
        user=f"{user.display_name} ({user.tg_id})",
        text=Html(_message_preview(text, media_type)),
    )
    markup = kb([(t("btn_open_ticket"), open_ticket_url(ctx, ticket.id))]) if ctx.bot_username else None
    await ctx.notifier.to_staff(body, reply_markup=markup)


async def notify_ticket_message(
    ctx: AppContext, ticket: Ticket, user: User, text: str | None, media_type: str | None
) -> None:
    """New user message on an existing ticket: DM the assignee (swipe-reply enabled), else the staff group."""
    body = t(
        "staff_ticket_message",
        id=ticket.id,
        user=f"{user.display_name} ({user.tg_id})",
        text=Html(_message_preview(text, media_type)),
    )
    if ticket.assigned_to_id is not None:
        async with ctx.sessionmaker() as session:
            staff = await session.get(User, ticket.assigned_to_id)
        if staff is not None:
            markup = kb([(t("btn_open_ticket"), StTkCb(a="v", id=ticket.id))])
            sent = await ctx.notifier.to_user(staff.tg_id, body, reply_markup=markup)
            await remember_ref(ctx, sent, ticket.id)
            return
    markup2 = kb([(t("btn_open_ticket"), open_ticket_url(ctx, ticket.id))]) if ctx.bot_username else None
    await ctx.notifier.to_staff(body, reply_markup=markup2)


async def remember_ref(ctx: AppContext, sent: Message | None, ticket_id: int) -> None:
    if sent is None:
        return
    async with ctx.sessionmaker() as session:
        await SupportService(session).add_ref(sent.chat.id, sent.message_id, ticket_id)
        await session.commit()


async def deliver_staff_reply(
    ctx: AppContext,
    ticket: Ticket,
    user: User,
    text: str | None,
    media_type: str | None,
    file_id: str | None,
) -> bool:
    """Send a staff reply to the ticket owner. Returns False if the user can't be reached."""
    caption = t("ticket_staff_reply", id=ticket.id, text=text or "")
    markup: InlineKeyboardMarkup = kb([(t("btn_reply"), TkCb(a="rp", id=ticket.id))])
    sent: Message | None
    if media_type == "photo" and file_id:
        sent = await ctx.notifier.send(user.tg_id, caption, photo=file_id, reply_markup=markup)
    elif media_type == "document" and file_id:
        sent = await ctx.notifier.send(user.tg_id, caption, reply_markup=markup)
        if sent is not None:
            try:
                await ctx.bot.send_document(user.tg_id, file_id)
            except Exception:
                log.warning("Could not forward document for ticket %s", ticket.id)
    else:
        sent = await ctx.notifier.to_user(user.tg_id, caption, reply_markup=markup)
    await remember_ref(ctx, sent, ticket.id)
    return sent is not None
