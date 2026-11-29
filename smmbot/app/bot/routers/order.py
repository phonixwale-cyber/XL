"""Order FSM: link → quantity → confirmation card → idempotent confirm."""

from __future__ import annotations

import logging
import secrets
from decimal import Decimal

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.callbacks import DepCb, OrdCb
from app.bot.states import OrderFlow
from app.bot.texts import t
from app.bot.utils import answer_cb, edit_or_send, kb, main_menu_kb, remove_markup, reply
from app.bot.views import money
from app.context import AppContext
from app.db.models import User
from app.services.catalog import CatalogService
from app.services.fx import FxUnavailableError
from app.services.orders import (
    OrderingPausedError,
    OrderService,
    PriceChangedError,
    QuantityOutOfRangeError,
    ServiceUnavailableError,
)
from app.services.pricing import PricingLossError, PricingService, Quote
from app.services.settings import SettingsService
from app.services.wallet import InsufficientFundsError
from app.utils.text import validate_link

log = logging.getLogger(__name__)
router = Router(name="order")

DRAFT_TTL = 3600


def _draft_key(user_id: int, token: str) -> str:
    return f"draft:{user_id}:{token}"


async def _alert_loss(ctx: AppContext, quote: Quote) -> None:
    await ctx.notifier.to_owners(
        f"🛑 <b>Order blocked: price below cost</b>\nService #{quote.shop_service_id}: charge "
        f"{money(ctx.config, quote.charge)} ≤ cost {money(ctx.config, quote.cost)}.\n"
        "Check the margin and the exchange rate in /admin → 💹 Pricing.",
        key=f"loss:{quote.shop_service_id}",
        cooldown=1800,
    )


async def _confirmation(
    ctx: AppContext, state: FSMContext, user: User, quote: Quote, link: str, service_name: str
) -> tuple[str, InlineKeyboardMarkup]:
    if user.balance < quote.charge:
        await state.clear()
        text = t(
            "order_insufficient",
            charge=money(ctx.config, quote.charge),
            balance=money(ctx.config, user.balance),
            shortfall=money(ctx.config, quote.charge - user.balance),
        )
        return text, kb([(t("btn_add_funds"), DepCb(a="menu"))])
    token = secrets.token_urlsafe(6)
    await ctx.redis.set(_draft_key(user.id, token), b"1", ex=DRAFT_TTL)
    await state.set_state(OrderFlow.confirm)
    await state.update_data(quantity=quote.quantity, charge=str(quote.charge), token=token)
    text = t(
        "order_confirm",
        name=service_name,
        id=quote.shop_service_id,
        link=link,
        quantity=quote.quantity,
        price=money(ctx.config, quote.price_per_1000),
        charge=money(ctx.config, quote.charge),
        after=money(ctx.config, user.balance - quote.charge),
    )
    markup = kb([(t("btn_confirm"), OrdCb(a="cf", tok=token)), (t("btn_cancel"), OrdCb(a="cx", tok=token))])
    return text, markup


@router.message(OrderFlow.link, F.text)
async def order_link(message: Message, state: FSMContext, ctx: AppContext, session: AsyncSession) -> None:
    link = (message.text or "").strip()
    if not validate_link(link):
        await reply(message, t("order_bad_link"))
        return
    data = await state.get_data()
    svc = await CatalogService(session).get_visible(int(data.get("service_id", 0)))
    if svc is None:
        await state.clear()
        await reply(message, t("service_unavailable"), main_menu_kb())
        return
    try:
        price = money(ctx.config, await PricingService(session, ctx.config, ctx.fx).price_per_1000(svc))
    except FxUnavailableError:
        await state.clear()
        await reply(message, t("order_unavailable"), main_menu_kb())
        return
    await state.update_data(link=link)
    await state.set_state(OrderFlow.quantity)
    await reply(message, t("order_ask_quantity", min=svc.min_qty, max=svc.max_qty, price=price))


@router.message(OrderFlow.quantity, F.text)
async def order_quantity(
    message: Message, state: FSMContext, ctx: AppContext, session: AsyncSession, user: User
) -> None:
    data = await state.get_data()
    svc = await CatalogService(session).get_visible(int(data.get("service_id", 0)))
    if svc is None:
        await state.clear()
        await reply(message, t("service_unavailable"), main_menu_kb())
        return
    raw = (message.text or "").strip().replace(",", "").replace(" ", "")
    if not raw.isdigit() or not svc.min_qty <= int(raw) <= svc.max_qty:
        await reply(message, t("order_bad_quantity", min=svc.min_qty, max=svc.max_qty))
        return
    quantity = int(raw)
    try:
        quote = await PricingService(session, ctx.config, ctx.fx).quote(svc, quantity)
    except PricingLossError as exc:
        await state.clear()
        await _alert_loss(ctx, exc.quote)
        await reply(message, t("order_unavailable"), main_menu_kb())
        return
    except FxUnavailableError:
        await state.clear()
        await reply(message, t("order_unavailable"), main_menu_kb())
        return
    text, markup = await _confirmation(ctx, state, user, quote, str(data.get("link", "")), svc.display_name)
    await reply(message, text, markup)


@router.callback_query(OrdCb.filter(F.a == "cx"))
async def order_cancel(cb: CallbackQuery, callback_data: OrdCb, state: FSMContext, ctx: AppContext, user: User) -> None:
    await ctx.redis.delete(_draft_key(user.id, callback_data.tok))
    await answer_cb(cb)
    data = await state.get_data()
    if data.get("token") == callback_data.tok:
        await state.clear()
    await edit_or_send(cb, t("order_cancelled"))


@router.callback_query(OrdCb.filter(F.a == "cf"))
async def order_confirm(
    cb: CallbackQuery,
    callback_data: OrdCb,
    state: FSMContext,
    ctx: AppContext,
    session: AsyncSession,
    user: User,
) -> None:
    # Consume the draft token atomically: a double tap can never create two orders.
    consumed = await ctx.redis.delete(_draft_key(user.id, callback_data.tok))
    if not consumed:
        await answer_cb(cb, t("order_already_processed"))
        await remove_markup(cb)
        return
    await answer_cb(cb)
    await remove_markup(cb)
    data = await state.get_data()
    if data.get("token") != callback_data.tok:
        await edit_or_send(cb, t("expired_button"))
        return
    service_id = int(data.get("service_id", 0))
    link = str(data.get("link", ""))
    quantity = int(data.get("quantity", 0))
    expected = Decimal(str(data.get("charge", "0")))
    orders = OrderService(session, ctx.config, ctx.fx)
    try:
        order = await orders.place(user, service_id, link, quantity, expected)
    except PriceChangedError as exc:
        svc = await CatalogService(session).get_visible(service_id)
        name = svc.display_name if svc else str(service_id)
        text, markup = await _confirmation(ctx, state, user, exc.quote, link, name)
        await edit_or_send(cb, t("order_price_changed") + "\n\n" + text, markup)
        return
    except InsufficientFundsError as exc:
        await state.clear()
        text = t(
            "order_insufficient",
            charge=money(ctx.config, exc.required),
            balance=money(ctx.config, exc.balance),
            shortfall=money(ctx.config, exc.shortfall),
        )
        await edit_or_send(cb, text, kb([(t("btn_add_funds"), DepCb(a="menu"))]))
        return
    except OrderingPausedError:
        await state.clear()
        await edit_or_send(cb, t("ordering_paused"))
        return
    except PricingLossError as exc:
        await state.clear()
        await _alert_loss(ctx, exc.quote)
        await edit_or_send(cb, t("order_unavailable"))
        return
    except (FxUnavailableError, ServiceUnavailableError, QuantityOutOfRangeError):
        await state.clear()
        await edit_or_send(cb, t("order_unavailable"))
        return
    await session.commit()
    await state.clear()
    await session.refresh(user)
    await edit_or_send(
        cb,
        t(
            "order_placed",
            id=order.id,
            name=order.service_name,
            quantity=order.quantity,
            charge=money(ctx.config, order.charge),
            balance=money(ctx.config, user.balance),
        ),
    )
    if await SettingsService(session, ctx.config).notify_enabled("orders"):
        await ctx.notifier.to_log(f"🛒 New order #{order.id} · {money(ctx.config, order.charge)} · user {user.tg_id}")
    # Wake the submitter so the order goes out immediately.
    ctx.wake("order_submitter")
