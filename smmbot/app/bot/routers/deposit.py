"""Add Funds: network → amount → invoice (exact amount, QR, expiry), I've paid, cancel, history."""

from __future__ import annotations

import contextlib
import io
import logging
from decimal import Decimal, InvalidOperation

import qrcode
from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.callbacks import DepCb, MenuCb
from app.bot.states import DepositFlow
from app.bot.texts import Html, all_labels, t
from app.bot.utils import answer_cb, edit_or_send, kb, main_menu_kb, reply
from app.bot.views import INVOICE_STATUS_TEXT, money
from app.context import AppContext
from app.db.enums import InvoiceStatus
from app.db.models import Invoice, User
from app.payments.base import NETWORK_LABELS, MatchMethod, PaymentNetwork
from app.payments.invoices import AmountOutOfRangeError, InvoiceError, InvoiceService
from app.services.fx import PriceUnavailableError
from app.utils.money import fmt_crypto
from app.utils.text import TG_CAPTION_LIMIT
from app.utils.timeutil import fmt_dt

log = logging.getLogger(__name__)
# Commands and menu buttons register on the first router so they work from ANY FSM state.
from app.bot.routers.common import router as entry_router  # noqa: E402

router = Router(name="deposit")

PRESETS = {"USD": ["5", "10", "25", "50", "100"], "INR": ["500", "1000", "2500", "5000", "10000"]}
PAID_CHECK_COOLDOWN = 30


async def available_networks(ctx: AppContext) -> list[PaymentNetwork]:
    result = []
    for name in ("trc20", "bep20", "ton"):
        if not ctx.network_enabled(name):
            continue
        if name == "ton" and await ctx.prices.try_ton_usd() is None:
            continue  # no TON price → temporarily hide TON
        result.append(ctx.networks[name])
    return result


async def deposit_menu(ctx: AppContext, user: User) -> tuple[str, InlineKeyboardMarkup]:
    networks = await available_networks(ctx)
    if not networks:
        return t("deposit_no_networks"), kb([(t("btn_deposit_history"), DepCb(a="hist"))])
    rows: list[list[tuple[str, DepCb]]] = [[(net.label, DepCb(a="net", net=net.name))] for net in networks]
    rows.append([(t("btn_deposit_history"), DepCb(a="hist"))])
    return t("deposit_choose_network", balance=money(ctx.config, user.balance)), kb(*rows)


@entry_router.message(Command("deposit"))
@entry_router.message(F.text.in_(all_labels("btn_add_funds")))
async def cmd_deposit(message: Message, state: FSMContext, ctx: AppContext, user: User) -> None:
    await state.clear()
    text, markup = await deposit_menu(ctx, user)
    await reply(message, text, markup)


@router.callback_query(DepCb.filter(F.a == "menu"))
async def cb_deposit(cb: CallbackQuery, state: FSMContext, ctx: AppContext, user: User) -> None:
    await state.clear()
    await answer_cb(cb)
    text, markup = await deposit_menu(ctx, user)
    await edit_or_send(cb, text, markup)


@router.callback_query(DepCb.filter(F.a == "net"))
async def cb_network(cb: CallbackQuery, callback_data: DepCb, ctx: AppContext, session: AsyncSession) -> None:
    if callback_data.net not in {n.name for n in await available_networks(ctx)}:
        await answer_cb(cb, t("deposit_network_unavailable"), alert=True)
        return
    await answer_cb(cb)
    minimum, _ = await InvoiceService(session, ctx.config, ctx.fx, ctx.prices).limits()
    presets = [p for p in PRESETS[ctx.config.shop_currency] if Decimal(p) >= minimum]
    rows: list[list[tuple[str, DepCb]]] = []
    for i in range(0, len(presets), 3):
        rows.append(
            [(money(ctx.config, Decimal(p)), DepCb(a="amt", net=callback_data.net, amt=p)) for p in presets[i : i + 3]]
        )
    rows.append([(t("btn_custom_amount"), DepCb(a="own", net=callback_data.net))])
    rows.append([(t("btn_back"), DepCb(a="menu"))])
    text = t("deposit_choose_amount", network=NETWORK_LABELS[callback_data.net], min=money(ctx.config, minimum))
    await edit_or_send(cb, text, kb(*rows))


@router.callback_query(DepCb.filter(F.a == "own"))
async def cb_custom_amount(
    cb: CallbackQuery, callback_data: DepCb, state: FSMContext, ctx: AppContext, session: AsyncSession
) -> None:
    await answer_cb(cb)
    minimum, maximum = await InvoiceService(session, ctx.config, ctx.fx, ctx.prices).limits()
    await state.set_state(DepositFlow.amount)
    await state.update_data(network=callback_data.net)
    await edit_or_send(
        cb,
        t(
            "deposit_ask_amount",
            currency=ctx.config.shop_currency,
            min=money(ctx.config, minimum),
            max=money(ctx.config, maximum),
        ),
    )


def qr_png(payload: str) -> bytes:
    img = qrcode.make(payload, box_size=8, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def invoice_text(ctx: AppContext, network: PaymentNetwork, invoice: Invoice) -> str:
    places = 9 if network.asset == "TON" else 2
    comment_block = t("invoice_comment_block", comment=invoice.comment) if invoice.comment else ""
    if network.match_method == MatchMethod.COMMENT:
        warning = t("invoice_warning_ton")
    else:
        warning = t("invoice_warning_usdt", asset=network.asset, network=network.label)
    return t(
        "invoice",
        code=invoice.code,
        network=network.label,
        amount=fmt_crypto(invoice.amount, places),
        asset=network.asset,
        address=invoice.address,
        comment_block=Html(comment_block),
        credit=money(ctx.config, (invoice.amount * invoice.rate).quantize(Decimal("0.01"))),
        expires=fmt_dt(invoice.expires_at, ctx.config.tz, with_tz=True),
        warning=Html(warning),
    )


def invoice_keyboard(network: PaymentNetwork, invoice: Invoice) -> InlineKeyboardMarkup:
    rows: list[list[tuple[str, DepCb | str]]] = []
    url = network.pay_url(invoice)
    if url:
        rows.append([(t("btn_pay_wallet"), url)])
    rows.append([(t("btn_paid"), DepCb(a="paid", inv=invoice.id))])
    rows.append(
        [
            (t("btn_cancel_invoice"), DepCb(a="cx", inv=invoice.id)),
            (t("btn_payment_problem"), DepCb(a="prob", inv=invoice.id)),
        ]
    )
    return kb(*rows)


async def _create_invoice(
    event: CallbackQuery | Message,
    ctx: AppContext,
    session: AsyncSession,
    user: User,
    network_name: str,
    amount: Decimal,
) -> bool:
    networks = {n.name: n for n in await available_networks(ctx)}
    network = networks.get(network_name)
    target_chat = event.from_user.id if event.from_user else user.tg_id
    if network is None:
        await _say(event, t("deposit_network_unavailable"))
        return True
    service = InvoiceService(session, ctx.config, ctx.fx, ctx.prices)
    try:
        invoice = await service.create(user, network, amount)
    except AmountOutOfRangeError as exc:
        await _say(
            event, t("deposit_bad_amount", min=money(ctx.config, exc.minimum), max=money(ctx.config, exc.maximum))
        )
        return False
    except PriceUnavailableError:
        await _say(event, t("invoice_no_price") if network.asset == "TON" else t("invoice_created_failed"))
        return True
    except InvoiceError:
        log.exception("Invoice creation failed")
        await _say(event, t("invoice_created_failed"))
        return True
    await session.commit()
    text = invoice_text(ctx, network, invoice)
    markup = invoice_keyboard(network, invoice)
    bot = ctx.bot
    sent: Message | None = None
    photo = BufferedInputFile(qr_png(network.qr_payload(invoice)), f"{invoice.code}.png")
    try:
        if len(text) <= TG_CAPTION_LIMIT:
            sent = await bot.send_photo(target_chat, photo, caption=text, reply_markup=markup)
        else:
            await bot.send_photo(target_chat, photo)
            sent = await bot.send_message(target_chat, text, reply_markup=markup)
    except TelegramBadRequest as exc:
        log.warning("Invoice photo failed (%s); sending text only", exc.message)
        sent = await bot.send_message(target_chat, text, reply_markup=markup)
    if sent is not None:
        invoice.chat_id = sent.chat.id
        invoice.message_id = sent.message_id
        await session.commit()
    ctx.wake(f"watcher_{network.name}")
    return True


async def _say(event: CallbackQuery | Message, text: str) -> None:
    if isinstance(event, CallbackQuery):
        await answer_cb(event)
        await edit_or_send(event, text, kb([(t("btn_back"), DepCb(a="menu"))]))
    else:
        await reply(event, text)


@router.callback_query(DepCb.filter(F.a == "amt"))
async def cb_amount(
    cb: CallbackQuery, callback_data: DepCb, state: FSMContext, ctx: AppContext, session: AsyncSession, user: User
) -> None:
    await state.clear()
    try:
        amount = Decimal(callback_data.amt)
    except InvalidOperation:
        await answer_cb(cb, t("expired_button"))
        return
    await answer_cb(cb)
    await _create_invoice(cb, ctx, session, user, callback_data.net, amount)


@router.message(DepositFlow.amount, F.text)
async def deposit_amount_input(
    message: Message, state: FSMContext, ctx: AppContext, session: AsyncSession, user: User
) -> None:
    data = await state.get_data()
    raw = (message.text or "").strip().replace(",", ".").lstrip("$₹").strip()
    minimum, maximum = await InvoiceService(session, ctx.config, ctx.fx, ctx.prices).limits()
    try:
        amount = Decimal(raw)
        if not amount.is_finite():
            raise InvalidOperation
    except InvalidOperation:
        await reply(message, t("deposit_bad_amount", min=money(ctx.config, minimum), max=money(ctx.config, maximum)))
        return
    done = await _create_invoice(message, ctx, session, user, str(data.get("network", "")), amount)
    if done:
        await state.clear()


@router.callback_query(DepCb.filter(F.a == "paid"))
async def cb_paid(cb: CallbackQuery, callback_data: DepCb, ctx: AppContext, session: AsyncSession, user: User) -> None:
    service = InvoiceService(session, ctx.config, ctx.fx, ctx.prices)
    invoice = await service.get_for_user(user.id, callback_data.inv)
    if invoice is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    if invoice.status == InvoiceStatus.PAID:
        await answer_cb(cb, t("invoice_already_paid"), alert=True)
        return
    ttl_key = f"paidcheck:{invoice.id}"
    if not await ctx.redis.set(ttl_key, b"1", nx=True, ex=PAID_CHECK_COOLDOWN):
        ttl = await ctx.redis.ttl(ttl_key)
        await answer_cb(cb, t("invoice_check_wait", seconds=max(int(ttl), 1)))
        return
    await answer_cb(cb)
    watcher = ctx.watchers.get(invoice.network)
    if watcher is not None:
        try:
            await watcher.run_once()
        except Exception as exc:
            log.info("Manual payment check failed: %s", exc)
    await session.refresh(invoice)
    if invoice.status == InvoiceStatus.PAID:
        await session.refresh(user)
        await reply_to(
            cb,
            t(
                "invoice_paid",
                code=invoice.code,
                amount=money(ctx.config, invoice.credited_amount or 0),
                balance=money(ctx.config, user.balance),
            ),
        )
    else:
        await reply_to(cb, t("invoice_not_found_yet"))


async def reply_to(cb: CallbackQuery, text: str) -> None:
    if cb.bot is not None:
        await cb.bot.send_message(cb.from_user.id, text)


@router.callback_query(DepCb.filter(F.a == "cx"))
async def cb_cancel_invoice(
    cb: CallbackQuery, callback_data: DepCb, ctx: AppContext, session: AsyncSession, user: User
) -> None:
    service = InvoiceService(session, ctx.config, ctx.fx, ctx.prices)
    invoice = await service.get_for_user(user.id, callback_data.inv)
    if invoice is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    if not await service.cancel(invoice):
        await answer_cb(cb, t("invoice_not_active"), alert=True)
        return
    await session.commit()
    await answer_cb(cb)
    msg = cb.message
    if isinstance(msg, Message):
        with contextlib.suppress(TelegramBadRequest):
            await msg.edit_reply_markup(reply_markup=None)
    await reply_to(cb, t("invoice_cancelled", code=invoice.code))
    if cb.bot is not None:
        await cb.bot.send_message(cb.from_user.id, t("main_menu"), reply_markup=main_menu_kb())


@router.callback_query(DepCb.filter(F.a == "prob"))
async def cb_payment_problem(
    cb: CallbackQuery, callback_data: DepCb, state: FSMContext, ctx: AppContext, session: AsyncSession, user: User
) -> None:
    from app.bot.routers.support_user import start_payment_problem

    invoice = await InvoiceService(session, ctx.config, ctx.fx, ctx.prices).get_for_user(user.id, callback_data.inv)
    if invoice is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    await answer_cb(cb)
    await start_payment_problem(cb, state, ctx, session, user, invoice)


@router.callback_query(DepCb.filter(F.a == "hist"))
async def cb_history(cb: CallbackQuery, ctx: AppContext, session: AsyncSession, user: User) -> None:
    await answer_cb(cb)
    invoices = await InvoiceService(session, ctx.config, ctx.fx, ctx.prices).recent_for_user(user.id, 10)
    if not invoices:
        text = t("deposit_history_empty")
    else:
        lines = [t("deposit_history_title")]
        for inv in invoices:
            amount = inv.credited_amount if inv.credited_amount is not None else inv.requested_amount
            lines.append(
                t(
                    "deposit_history_line",
                    date=fmt_dt(inv.created_at, ctx.config.tz),
                    amount=money(ctx.config, amount),
                    network=NETWORK_LABELS.get(inv.network, inv.network),
                    status=INVOICE_STATUS_TEXT[inv.status],
                )
            )
        text = "\n".join(lines)
    await edit_or_send(cb, text, kb([(t("btn_add_funds"), DepCb(a="menu"))], [(t("btn_home"), MenuCb(a="home"))]))
