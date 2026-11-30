"""Customer support: new ticket (category → optional order/invoice → message), my tickets, replies."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, Filter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.callbacks import MenuCb, TkCb
from app.bot.notifications import notify_new_ticket, notify_ticket_message
from app.bot.states import TicketFlow, TicketReplyFlow
from app.bot.texts import Html, all_labels, t
from app.bot.utils import (
    PAGE_SIZE,
    answer_cb,
    btn,
    edit_or_send,
    kb,
    kb_rows,
    main_menu_kb,
    nav_row,
    pages_count,
    reply,
)
from app.bot.views import TICKET_EMOJI
from app.context import AppContext
from app.db.enums import Role, TicketCategory, TicketStatus
from app.db.models import Invoice, Ticket, User
from app.payments.base import PaymentNetwork
from app.payments.invoices import InvoiceService
from app.services.orders import OrderService
from app.services.support import (
    MAX_MESSAGE_LEN,
    MAX_OPEN_TICKETS,
    SupportService,
    TicketClosedError,
    TicketLimitError,
)
from app.utils.text import truncate
from app.utils.timeutil import fmt_age, fmt_dt, utcnow

log = logging.getLogger(__name__)
# Commands and menu buttons register on the first router so they work from ANY FSM state.
from app.bot.routers.common import router as entry_router  # noqa: E402

router = Router(name="support_user")
swipe_router = Router(name="support_user_swipe")

TICKET_COOLDOWN = 60


def extract_content(message: Message) -> tuple[str | None, str | None, str | None] | None:
    """(text, media_type, file_id) for text/photo/document messages, else None."""
    if message.photo:
        return message.caption, "photo", message.photo[-1].file_id
    if message.document:
        return message.caption, "document", message.document.file_id
    if message.text:
        return message.text, None, None
    return None


async def support_menu(session: AsyncSession, user: User) -> tuple[str, InlineKeyboardMarkup]:
    open_count = await SupportService(session).open_count(user.id)
    text = t("support_menu", open=open_count, max=MAX_OPEN_TICKETS)
    return text, kb(
        [(t("btn_new_ticket"), TkCb(a="new"))],
        [(t("btn_my_tickets"), TkCb(a="list"))],
        [(t("btn_faq"), MenuCb(a="faq"))],
    )


@entry_router.message(Command("support"))
@entry_router.message(F.text.in_(all_labels("btn_support")))
async def cmd_support(message: Message, state: FSMContext, session: AsyncSession, user: User) -> None:
    await state.clear()
    text, markup = await support_menu(session, user)
    await reply(message, text, markup)


@router.callback_query(TkCb.filter(F.a == "menu"))
async def cb_support(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    await state.clear()
    await answer_cb(cb)
    text, markup = await support_menu(session, user)
    await edit_or_send(cb, text, markup)


@router.callback_query(TkCb.filter(F.a == "new"))
async def cb_new_ticket(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    if await SupportService(session).open_count(user.id) >= MAX_OPEN_TICKETS:
        await answer_cb(cb, t("ticket_limit", max=MAX_OPEN_TICKETS), alert=True)
        return
    await state.clear()
    await answer_cb(cb)
    rows = [[(t(f"ticket_cat_{c.value}"), TkCb(a="cat", cat=c.value))] for c in TicketCategory]
    rows.append([(t("btn_back"), TkCb(a="menu"))])
    await edit_or_send(cb, t("ticket_choose_category"), kb(*rows))


def _skip_kb() -> InlineKeyboardMarkup:
    return kb([(t("btn_skip"), TkCb(a="skip"))], [(t("btn_cancel"), TkCb(a="menu"))])


@router.callback_query(TkCb.filter(F.a == "cat"))
async def cb_ticket_category(cb: CallbackQuery, callback_data: TkCb, state: FSMContext) -> None:
    try:
        category = TicketCategory(callback_data.cat)
    except ValueError:
        await answer_cb(cb, t("expired_button"))
        return
    await answer_cb(cb)
    await state.clear()
    await state.update_data(category=category.value)
    if category == TicketCategory.OTHER:
        await state.set_state(TicketFlow.message)
        await edit_or_send(cb, t("ticket_ask_message"))
        return
    await state.set_state(TicketFlow.ref)
    key = "ticket_ask_ref_invoice" if category == TicketCategory.PAYMENT else "ticket_ask_ref_order"
    await edit_or_send(cb, t(key), _skip_kb())


async def _after_ref(event: Message | CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    if data.get("category") == TicketCategory.PAYMENT.value:
        await state.set_state(TicketFlow.txhash)
        text, markup = t("ticket_ask_txhash"), _skip_kb()
    else:
        await state.set_state(TicketFlow.message)
        text, markup = t("ticket_ask_message"), kb([(t("btn_cancel"), TkCb(a="menu"))])
    if isinstance(event, CallbackQuery):
        await edit_or_send(event, text, markup)
    else:
        await reply(event, text, markup)


@router.message(TicketFlow.ref, F.text)
async def ticket_ref(message: Message, state: FSMContext, ctx: AppContext, session: AsyncSession, user: User) -> None:
    data = await state.get_data()
    value = (message.text or "").strip()
    if data.get("category") == TicketCategory.PAYMENT.value:
        invoice = await InvoiceService(session, ctx.config, ctx.fx, ctx.prices).find_by_code(value, user.id)
        if invoice is None:
            await reply(message, t("ticket_bad_ref_invoice"), _skip_kb())
            return
        await state.update_data(invoice_id=invoice.id)
    else:
        digits = value.lstrip("#")
        order = (
            await OrderService(session, ctx.config, ctx.fx).get_for_user(user.id, int(digits))
            if digits.isdigit() and len(digits) <= 18
            else None
        )
        if order is None:
            await reply(message, t("ticket_bad_ref_order"), _skip_kb())
            return
        await state.update_data(order_id=order.id)
    await _after_ref(message, state)


@router.message(TicketFlow.txhash, F.text)
async def ticket_txhash(message: Message, state: FSMContext) -> None:
    value = (message.text or "").strip()
    if not PaymentNetwork.looks_like_tx_hash(value):
        await reply(message, t("ticket_bad_txhash"), _skip_kb())
        return
    await state.update_data(tx_hash=value)
    await state.set_state(TicketFlow.message)
    await reply(message, t("ticket_ask_message"), kb([(t("btn_cancel"), TkCb(a="menu"))]))


@router.callback_query(TkCb.filter(F.a == "skip"))
async def cb_skip(cb: CallbackQuery, state: FSMContext) -> None:
    current = await state.get_state()
    await answer_cb(cb)
    if current == TicketFlow.ref.state:
        await _after_ref(cb, state)
    elif current == TicketFlow.txhash.state:
        await state.set_state(TicketFlow.message)
        await edit_or_send(cb, t("ticket_ask_message"), kb([(t("btn_cancel"), TkCb(a="menu"))]))
    else:
        await edit_or_send(cb, t("expired_button"))


async def start_payment_problem(
    cb: CallbackQuery, state: FSMContext, ctx: AppContext, session: AsyncSession, user: User, invoice: Invoice
) -> None:
    await state.clear()
    await state.update_data(
        category=TicketCategory.PAYMENT.value, invoice_id=invoice.id, prefill=t("payment_prefill", code=invoice.code)
    )
    await state.set_state(TicketFlow.txhash)
    if cb.bot is not None:
        await cb.bot.send_message(cb.from_user.id, t("ticket_ask_txhash"), reply_markup=_skip_kb())


@router.message(TicketFlow.message)
async def ticket_message(
    message: Message, state: FSMContext, ctx: AppContext, session: AsyncSession, user: User
) -> None:
    content = extract_content(message)
    if content is None:
        await reply(message, t("ticket_message_unsupported"))
        return
    text, media_type, file_id = content
    if text and len(text) > MAX_MESSAGE_LEN:
        await reply(message, t("ticket_message_too_long"))
        return
    data = await state.get_data()
    prefill = data.get("prefill")
    if prefill:
        text = f"{prefill}\n{text}" if text else prefill
    if not await ctx.redis.set(f"ticket_rl:{user.id}", b"1", nx=True, ex=TICKET_COOLDOWN):
        await reply(message, t("ticket_rate_limited"))
        return
    try:
        ticket = await SupportService(session).create_ticket(
            user,
            TicketCategory(data.get("category", TicketCategory.OTHER.value)),
            text=text,
            media_type=media_type,
            file_id=file_id,
            order_id=data.get("order_id"),
            invoice_id=data.get("invoice_id"),
            tx_hash=data.get("tx_hash"),
        )
    except TicketLimitError:
        await state.clear()
        await reply(message, t("ticket_limit", max=MAX_OPEN_TICKETS), main_menu_kb())
        return
    await session.commit()
    await state.clear()
    await reply(message, t("ticket_created", id=ticket.id), main_menu_kb())
    await notify_new_ticket(ctx, ticket, user, text, media_type)


async def tickets_list_view(session: AsyncSession, user: User, page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
    service = SupportService(session)
    _, total = await service.list_for_user(user.id, 0, 1)
    if total == 0:
        return t("tickets_empty"), kb([(t("btn_new_ticket"), TkCb(a="new"))], [(t("btn_back"), TkCb(a="menu"))])
    pages = pages_count(total)
    page = min(max(page, 0), pages - 1)
    tickets, _ = await service.list_for_user(user.id, page * PAGE_SIZE, PAGE_SIZE)
    now = utcnow()
    rows = [
        [
            btn(
                t(
                    "ticket_line",
                    emoji=TICKET_EMOJI[tk.status],
                    id=tk.id,
                    category=t(f"ticket_cat_{tk.category.value}"),
                    age=fmt_age(now - tk.created_at),
                ),
                TkCb(a="v", id=tk.id, page=page),
            )
        ]
        for tk in tickets
    ]
    rows.append(nav_row(page, pages, lambda p: TkCb(a="list", page=p)))
    rows.append([btn(t("btn_back"), TkCb(a="menu"))])
    return t("tickets_title"), kb_rows(rows)


@router.callback_query(TkCb.filter(F.a == "list"))
async def cb_my_tickets(cb: CallbackQuery, callback_data: TkCb, session: AsyncSession, user: User) -> None:
    await answer_cb(cb)
    text, markup = await tickets_list_view(session, user, callback_data.page)
    await edit_or_send(cb, text, markup)


async def user_ticket_view(ctx: AppContext, session: AsyncSession, ticket: Ticket) -> tuple[str, InlineKeyboardMarkup]:
    messages = await SupportService(session).messages(ticket.id, include_internal=False)
    thread = ""
    for m in messages[-15:]:
        body = m.text or ""
        if m.media_type:
            body = (
                f"{t('ticket_media_' + m.media_type) if m.media_type in ('photo', 'document') else ''} {body}".strip()
            )
        thread += t(
            "ticket_thread_line",
            who=t("ticket_who_support") if m.is_staff else t("ticket_who_you"),
            date=fmt_dt(m.created_at, ctx.config.tz),
            text=truncate(body, 800),
        )
    ref = ""
    if ticket.order_id:
        ref += t("ticket_ref_order", id=ticket.order_id)
    if ticket.invoice_id:
        inv = await session.get(Invoice, ticket.invoice_id)
        if inv:
            ref += t("ticket_ref_invoice", code=inv.code)
    text = t(
        "ticket_view_user",
        id=ticket.id,
        category=t(f"ticket_cat_{ticket.category.value}"),
        status=t(f"status_{ticket.status.value}"),
        ref=Html(ref),
        thread=Html(thread),
    )
    rows: list[list[tuple[str, TkCb]]] = []
    if ticket.status == TicketStatus.OPEN:
        rows.append([(t("btn_reply"), TkCb(a="rp", id=ticket.id)), (t("btn_close_ticket"), TkCb(a="cl", id=ticket.id))])
    rows.append([(t("btn_back"), TkCb(a="list"))])
    return text, kb(*rows)


@router.callback_query(TkCb.filter(F.a == "v"))
async def cb_ticket(cb: CallbackQuery, callback_data: TkCb, ctx: AppContext, session: AsyncSession, user: User) -> None:
    ticket = await SupportService(session).get_for_user(user.id, callback_data.id)
    if ticket is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    await answer_cb(cb)
    text, markup = await user_ticket_view(ctx, session, ticket)
    await edit_or_send(cb, text, markup)


@router.callback_query(TkCb.filter(F.a == "rp"))
async def cb_ticket_reply(
    cb: CallbackQuery, callback_data: TkCb, state: FSMContext, session: AsyncSession, user: User
) -> None:
    ticket = await SupportService(session).get_for_user(user.id, callback_data.id)
    if ticket is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    if ticket.status != TicketStatus.OPEN:
        await answer_cb(cb, t("ticket_is_closed"), alert=True)
        return
    await answer_cb(cb)
    await state.clear()
    await state.set_state(TicketReplyFlow.message)
    await state.update_data(ticket_id=ticket.id)
    if cb.bot is not None:
        await cb.bot.send_message(cb.from_user.id, t("ticket_ask_reply"))


async def add_user_reply(message: Message, ctx: AppContext, session: AsyncSession, user: User, ticket: Ticket) -> bool:
    content = extract_content(message)
    if content is None:
        await reply(message, t("ticket_message_unsupported"))
        return False
    text, media_type, file_id = content
    if text and len(text) > MAX_MESSAGE_LEN:
        await reply(message, t("ticket_message_too_long"))
        return False
    try:
        await SupportService(session).add_message(
            ticket, user.id, is_staff=False, text=text, media_type=media_type, file_id=file_id
        )
    except TicketClosedError:
        await reply(message, t("ticket_is_closed"), main_menu_kb())
        return True
    await session.commit()
    await reply(message, t("ticket_reply_sent", id=ticket.id), main_menu_kb())
    await notify_ticket_message(ctx, ticket, user, text, media_type)
    return True


@router.message(TicketReplyFlow.message)
async def ticket_reply_message(
    message: Message, state: FSMContext, ctx: AppContext, session: AsyncSession, user: User
) -> None:
    data = await state.get_data()
    ticket = await SupportService(session).get_for_user(user.id, int(data.get("ticket_id", 0)))
    if ticket is None:
        await state.clear()
        await reply(message, t("not_found"), main_menu_kb())
        return
    if await add_user_reply(message, ctx, session, user, ticket):
        await state.clear()


@router.callback_query(TkCb.filter(F.a == "cl"))
async def cb_ticket_close(
    cb: CallbackQuery, callback_data: TkCb, ctx: AppContext, session: AsyncSession, user: User
) -> None:
    service = SupportService(session)
    ticket = await service.get_for_user(user.id, callback_data.id)
    if ticket is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    await service.close(ticket, user.id, "user")
    await session.commit()
    await answer_cb(cb)
    await edit_or_send(cb, t("ticket_closed_user", id=ticket.id), kb([(t("btn_back"), TkCb(a="list"))]))


class UserTicketReply(Filter):
    """A customer swipe-replied to a support message that belongs to one of their tickets."""

    async def __call__(
        self, message: Message, session: AsyncSession, user: User, role: Role
    ) -> bool | dict[str, Ticket]:
        if message.reply_to_message is None:
            return False
        ticket_id = await SupportService(session).ticket_for_ref(message.chat.id, message.reply_to_message.message_id)
        if ticket_id is None:
            return False
        ticket = await SupportService(session).get_for_user(user.id, ticket_id)
        if ticket is None:
            return False
        return {"ticket": ticket}


@swipe_router.message(UserTicketReply())
async def user_swipe_reply(
    message: Message, state: FSMContext, ctx: AppContext, session: AsyncSession, user: User, ticket: Ticket
) -> None:
    await state.clear()
    await add_user_reply(message, ctx, session, user, ticket)
