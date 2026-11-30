"""My Orders: paginated list, details, rate-limited refresh, refill/cancel requests (as tickets)."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.callbacks import MenuCb, MyOrdCb, TkCb
from app.bot.notifications import notify_new_ticket, notify_order_event
from app.bot.texts import all_labels, t
from app.bot.utils import PAGE_SIZE, answer_cb, btn, edit_or_send, kb, kb_rows, nav_row, pages_count, reply
from app.bot.views import ORDER_EMOJI, money, order_detail_view
from app.context import AppContext
from app.db.enums import OrderStatus, TicketCategory
from app.db.models import User
from app.provider.client import ProviderError
from app.services.orders import OrderService
from app.services.support import SupportService, TicketLimitError
from app.utils.text import truncate

log = logging.getLogger(__name__)
# Commands and menu buttons register on the first router so they work from ANY FSM state.
from app.bot.routers.common import router as entry_router  # noqa: E402

router = Router(name="my_orders")

REFRESH_COOLDOWN = 60


async def orders_list_view(
    ctx: AppContext, session: AsyncSession, user: User, page: int = 0
) -> tuple[str, InlineKeyboardMarkup]:
    service = OrderService(session, ctx.config, ctx.fx)
    _, total = await service.list_for_user(user.id, 0, 1)
    if total == 0:
        return t("orders_empty"), kb([(t("btn_new_order"), MenuCb(a="catalog"))])
    pages = pages_count(total)
    page = min(max(page, 0), pages - 1)
    orders, _ = await service.list_for_user(user.id, page * PAGE_SIZE, PAGE_SIZE)
    rows = [
        [
            btn(
                t(
                    "orders_line",
                    emoji=ORDER_EMOJI[o.status],
                    id=o.id,
                    name=truncate(o.service_name, 28),
                    quantity=o.quantity,
                    charge=money(ctx.config, o.charge),
                ),
                MyOrdCb(a="v", id=o.id, page=page),
            )
        ]
        for o in orders
    ]
    rows.append(nav_row(page, pages, lambda p: MyOrdCb(a="l", page=p)))
    return t("orders_title", total=total), kb_rows(rows)


@entry_router.message(Command("orders"))
@entry_router.message(F.text.in_(all_labels("btn_orders")))
async def cmd_orders(message: Message, state: FSMContext, ctx: AppContext, session: AsyncSession, user: User) -> None:
    await state.clear()
    text, markup = await orders_list_view(ctx, session, user)
    await reply(message, text, markup)


@router.callback_query(MyOrdCb.filter(F.a == "l"))
async def cb_orders(
    cb: CallbackQuery, callback_data: MyOrdCb, ctx: AppContext, session: AsyncSession, user: User
) -> None:
    await answer_cb(cb)
    text, markup = await orders_list_view(ctx, session, user, callback_data.page)
    await edit_or_send(cb, text, markup)


@entry_router.message(Command("order"))
async def cmd_order(
    message: Message, command: CommandObject, state: FSMContext, ctx: AppContext, session: AsyncSession, user: User
) -> None:
    await state.clear()
    arg = (command.args or "").strip().lstrip("#")
    if not arg.isdigit() or len(arg) > 18:
        await reply(message, t("order_usage"))
        return
    order = await OrderService(session, ctx.config, ctx.fx).get_for_user(user.id, int(arg))
    if order is None:
        await reply(message, t("order_not_found"))
        return
    text, markup = order_detail_view(ctx.config, order)
    await reply(message, text, markup)


@router.callback_query(MyOrdCb.filter(F.a == "v"))
async def cb_order(
    cb: CallbackQuery, callback_data: MyOrdCb, ctx: AppContext, session: AsyncSession, user: User
) -> None:
    order = await OrderService(session, ctx.config, ctx.fx).get_for_user(user.id, callback_data.id)
    if order is None:
        await answer_cb(cb, t("order_not_found"), alert=True)
        return
    await answer_cb(cb)
    text, markup = order_detail_view(ctx.config, order)
    await edit_or_send(cb, text, markup)


@router.callback_query(MyOrdCb.filter(F.a == "r"))
async def cb_refresh(
    cb: CallbackQuery, callback_data: MyOrdCb, ctx: AppContext, session: AsyncSession, user: User
) -> None:
    service = OrderService(session, ctx.config, ctx.fx)
    order = await service.get_for_user(user.id, callback_data.id)
    if order is None:
        await answer_cb(cb, t("order_not_found"), alert=True)
        return
    fresh = await ctx.redis.set(f"refresh:{order.id}", b"1", nx=True, ex=REFRESH_COOLDOWN)
    if not fresh:
        await answer_cb(cb, t("order_refresh_later"))
        return
    event = None
    if order.status == OrderStatus.PROCESSING and order.provider_order_id and ctx.provider.configured:
        try:
            status = await ctx.provider.order_status(order.provider_order_id)
            event = await service.apply_status(order.id, status)
            await session.commit()
        except ProviderError as exc:
            log.info("Manual refresh of order %s failed: %s", order.id, exc)
        await session.refresh(order)
    await answer_cb(cb, t("order_refreshed"))
    text, markup = order_detail_view(ctx.config, order)
    await edit_or_send(cb, text, markup)
    if event is not None:
        await notify_order_event(ctx, event)


async def _request_ticket(
    cb: CallbackQuery,
    order_id: int,
    category: TicketCategory,
    prefill_key: str,
    ctx: AppContext,
    session: AsyncSession,
    user: User,
) -> None:
    order = await OrderService(session, ctx.config, ctx.fx).get_for_user(user.id, order_id)
    if order is None:
        await answer_cb(cb, t("order_not_found"), alert=True)
        return
    limited = not await ctx.redis.set(f"ticket_rl:{user.id}", b"1", nx=True, ex=60)
    if limited:
        await answer_cb(cb, t("ticket_rate_limited"), alert=True)
        return
    text = t(prefill_key, id=order.id)
    try:
        ticket = await SupportService(session).create_ticket(user, category, text=text, order_id=order.id)
    except TicketLimitError:
        await ctx.redis.delete(f"ticket_rl:{user.id}")
        await answer_cb(cb, t("ticket_limit", max=3), alert=True)
        return
    await session.commit()
    await answer_cb(cb)
    await edit_or_send(
        cb,
        t("ticket_created", id=ticket.id),
        kb([(t("btn_reply"), TkCb(a="rp", id=ticket.id))], [(t("btn_back"), MyOrdCb(a="v", id=order.id))]),
    )
    await notify_new_ticket(ctx, ticket, user, text, None)


@router.callback_query(MyOrdCb.filter(F.a == "rf"))
async def cb_refill(
    cb: CallbackQuery, callback_data: MyOrdCb, ctx: AppContext, session: AsyncSession, user: User
) -> None:
    await _request_ticket(cb, callback_data.id, TicketCategory.REFILL, "refill_prefill", ctx, session, user)


@router.callback_query(MyOrdCb.filter(F.a == "cn"))
async def cb_cancel_request(
    cb: CallbackQuery, callback_data: MyOrdCb, ctx: AppContext, session: AsyncSession, user: User
) -> None:
    await _request_ticket(cb, callback_data.id, TicketCategory.CANCEL, "cancel_prefill", ctx, session, user)
