"""📦 Orders: search, full detail (provider IDs), force refresh, manual refunds, resolve uncertain orders."""

from __future__ import annotations

import logging
from decimal import Decimal

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.callbacks import AdmCb
from app.bot.notifications import notify_order_event
from app.bot.routers.admin.common import (
    ADMIN,
    InputContext,
    admin_input,
    ask_input,
    back_kb,
    parse_decimal,
    parse_int,
)
from app.bot.texts import t
from app.bot.utils import PAGE_SIZE, answer_cb, btn, edit_or_send, kb, kb_rows, nav_row, pages_count
from app.bot.views import ORDER_EMOJI, money, order_status_text
from app.context import AppContext
from app.db.enums import OrderStatus
from app.db.models import Order, User
from app.provider.client import ProviderError
from app.services.audit import AuditService
from app.services.orders import OrderService, RefundError
from app.utils.text import truncate
from app.utils.timeutil import fmt_dt

log = logging.getLogger(__name__)
router = Router(name="admin_orders")
BACK = AdmCb(s="or")


@router.callback_query(AdmCb.filter((F.s == "or") & (F.a == "")), flags=ADMIN)
async def cb_orders(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await answer_cb(cb)
    await edit_or_send(
        cb,
        t("adm_orders"),
        kb(
            [(t("adm_btn_find_order"), AdmCb(s="or", a="find"))],
            [(t("adm_btn_uncertain"), AdmCb(s="or", a="unc")), (t("adm_btn_recent_orders"), AdmCb(s="or", a="rec"))],
            [(t("btn_back"), AdmCb(s="m"))],
        ),
    )


async def order_card(ctx: AppContext, session: AsyncSession, order: Order) -> tuple[str, InlineKeyboardMarkup]:
    user = await session.get(User, order.user_id)
    text = t(
        "adm_order_card",
        id=order.id,
        user=f"{user.display_name} ({user.tg_id})" if user else "?",
        service=order.service_name,
        service_id=order.shop_service_id,
        link=order.link,
        quantity=order.quantity,
        price=money(ctx.config, order.price_per_1000),
        charge=money(ctx.config, order.charge),
        refunded=money(ctx.config, order.refunded_amount),
        emoji=ORDER_EMOJI[order.status],
        status=order_status_text(order.status),
        provider_status=order.provider_status or "—",
        provider_id=order.provider_order_id or "—",
        provider_charge=f"{order.provider_charge} {order.provider_currency or 'INR'}"
        if order.provider_charge is not None
        else "—",
        rate=str(order.provider_rate),
        fx=str(order.fx_rate),
        cost=money(ctx.config, order.cost) if order.cost is not None else "—",
        profit=money(ctx.config, order.profit) if order.profit is not None else "—",
        start_count=order.start_count if order.start_count is not None else "—",
        remains=order.remains if order.remains is not None else "—",
        error=truncate(order.last_error or "—", 300),
        created=fmt_dt(order.created_at, ctx.config.tz),
        finished=fmt_dt(order.finished_at, ctx.config.tz),
    )
    rows: list[list[tuple[str, AdmCb]]] = []
    if order.status == OrderStatus.PROCESSING:
        rows.append([(t("adm_btn_force_refresh"), AdmCb(s="or", a="ref", id=order.id))])
    if order.status == OrderStatus.UNCERTAIN:
        rows.append([(t("adm_btn_placed"), AdmCb(s="or", a="upl", id=order.id))])
        rows.append([(t("adm_btn_not_placed"), AdmCb(s="or", a="unp", id=order.id))])
    if (
        order.status not in (OrderStatus.QUEUED, OrderStatus.SUBMITTING, OrderStatus.UNCERTAIN)
        and order.charge > order.refunded_amount
    ):
        rows.append(
            [
                (t("adm_btn_refund_full"), AdmCb(s="or", a="rff", id=order.id)),
                (t("adm_btn_refund_partial"), AdmCb(s="or", a="rfp", id=order.id)),
            ]
        )
    if user is not None:
        rows.append([(t("adm_btn_open_user"), AdmCb(s="us", a="card", id=user.id))])
    rows.append([(t("btn_back"), BACK)])
    return text, kb(*rows)


@router.callback_query(AdmCb.filter((F.s == "or") & (F.a == "card")), flags=ADMIN)
async def cb_order_card(
    cb: CallbackQuery, callback_data: AdmCb, state: FSMContext, ctx: AppContext, session: AsyncSession
) -> None:
    await state.clear()
    order = await session.get(Order, callback_data.id)
    if order is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    await answer_cb(cb)
    text, markup = await order_card(ctx, session, order)
    await edit_or_send(cb, text, markup)


@router.callback_query(AdmCb.filter((F.s == "or") & (F.a == "find")), flags=ADMIN)
async def cb_find(cb: CallbackQuery, state: FSMContext) -> None:
    await ask_input(cb, state, "order_find", t("adm_ask_order_find"), BACK)


@admin_input("order_find")
async def input_order_find(ic: InputContext) -> bool:
    oid = parse_int(ic.text.lstrip("#"), minimum=1)
    order = await ic.session.get(Order, oid) if oid else None
    if order is None:
        return await ic.invalid(t("order_not_found"))
    text, markup = await order_card(ic.ctx, ic.session, order)
    await ic.say(text, markup)
    return True


async def _order_list(
    cb: CallbackQuery,
    callback_data: AdmCb,
    ctx: AppContext,
    session: AsyncSession,
    statuses: list[OrderStatus] | None,
    title_key: str,
) -> None:
    service = OrderService(session, ctx.config, ctx.fx)
    _, total = await service.list_by_status(statuses, 0, 1)
    pages = pages_count(total)
    page = min(max(callback_data.page, 0), pages - 1)
    orders, _ = await service.list_by_status(statuses, page * PAGE_SIZE, PAGE_SIZE)
    await answer_cb(cb)
    rows = [
        [
            btn(
                f"{ORDER_EMOJI[o.status]} #{o.id} · {truncate(o.service_name, 26)} · {money(ctx.config, o.charge)}",
                AdmCb(s="or", a="card", id=o.id),
            )
        ]
        for o in orders
    ]
    rows.append(nav_row(page, pages, lambda p: AdmCb(s="or", a=callback_data.a, page=p)))
    rows.append([btn(t("btn_back"), BACK)])
    await edit_or_send(cb, t(title_key, total=total), kb_rows(rows))


@router.callback_query(AdmCb.filter((F.s == "or") & (F.a == "unc")), flags=ADMIN)
async def cb_uncertain(cb: CallbackQuery, callback_data: AdmCb, ctx: AppContext, session: AsyncSession) -> None:
    await _order_list(cb, callback_data, ctx, session, [OrderStatus.UNCERTAIN], "adm_uncertain_title")


@router.callback_query(AdmCb.filter((F.s == "or") & (F.a == "rec")), flags=ADMIN)
async def cb_recent(cb: CallbackQuery, callback_data: AdmCb, ctx: AppContext, session: AsyncSession) -> None:
    await _order_list(cb, callback_data, ctx, session, None, "adm_recent_title")


@router.callback_query(AdmCb.filter((F.s == "or") & (F.a == "ref")), flags=ADMIN)
async def cb_force_refresh(cb: CallbackQuery, callback_data: AdmCb, ctx: AppContext, session: AsyncSession) -> None:
    service = OrderService(session, ctx.config, ctx.fx)
    order = await session.get(Order, callback_data.id)
    if order is None or order.status != OrderStatus.PROCESSING or order.provider_order_id is None:
        await answer_cb(cb, t("adm_refresh_not_possible"), alert=True)
        return
    try:
        status = await ctx.provider.order_status(order.provider_order_id)
    except ProviderError as exc:
        await answer_cb(cb, t("adm_provider_error", error=str(exc))[:190], alert=True)
        return
    event = await service.apply_status(order.id, status)
    await session.commit()
    await session.refresh(order)
    await answer_cb(cb, t("adm_status_now", status=status.status_text or "?")[:190])
    text, markup = await order_card(ctx, session, order)
    await edit_or_send(cb, text, markup)
    if event is not None:
        await notify_order_event(ctx, event)


@router.callback_query(AdmCb.filter((F.s == "or") & F.a.in_({"rff", "unp"})), flags=ADMIN)
async def cb_confirm(cb: CallbackQuery, callback_data: AdmCb) -> None:
    await answer_cb(cb)
    key = "adm_refund_full_q" if callback_data.a == "rff" else "adm_not_placed_q"
    await edit_or_send(
        cb,
        t(key, id=callback_data.id),
        kb(
            [
                (t("adm_yes"), AdmCb(s="or", a=callback_data.a + "y", id=callback_data.id)),
                (t("adm_no"), AdmCb(s="or", a="card", id=callback_data.id)),
            ]
        ),
    )


async def _after_refund(ctx: AppContext, session: AsyncSession, order: Order, amount: Decimal, actor: User) -> None:
    user = await session.get(User, order.user_id)
    if user is not None:
        await ctx.notifier.to_user(
            user.tg_id,
            t(
                "adm_refund_notice",
                id=order.id,
                amount=money(ctx.config, amount),
                balance=money(ctx.config, user.balance),
            ),
        )
    if actor.role.value == "admin":
        await ctx.notifier.to_owners(
            t("adm_owner_refund_notice", admin=actor.display_name, id=order.id, amount=money(ctx.config, amount))
        )


@router.callback_query(AdmCb.filter((F.s == "or") & (F.a == "rffy")), flags=ADMIN)
async def cb_refund_full(
    cb: CallbackQuery, callback_data: AdmCb, ctx: AppContext, session: AsyncSession, user: User
) -> None:
    service = OrderService(session, ctx.config, ctx.fx)
    try:
        amount = await service.admin_refund(callback_data.id, None, user.id)
    except RefundError as exc:
        await answer_cb(cb, t("adm_refund_failed", error=str(exc))[:190], alert=True)
        return
    await AuditService(session).log(user.id, "order_refund_full", f"order:{callback_data.id}", after=str(amount))
    await session.commit()
    order = await session.get(Order, callback_data.id)
    assert order is not None
    await session.refresh(order)
    await answer_cb(cb, t("adm_refunded", amount=money(ctx.config, amount)))
    await _after_refund(ctx, session, order, amount, user)
    text, markup = await order_card(ctx, session, order)
    await edit_or_send(cb, text, markup)


@router.callback_query(AdmCb.filter((F.s == "or") & (F.a == "rfp")), flags=ADMIN)
async def cb_refund_partial(
    cb: CallbackQuery, callback_data: AdmCb, state: FSMContext, ctx: AppContext, session: AsyncSession
) -> None:
    order = await session.get(Order, callback_data.id)
    if order is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    remaining = order.charge - order.refunded_amount
    await ask_input(
        cb,
        state,
        "order_refund",
        t("adm_ask_refund", max=money(ctx.config, remaining)),
        AdmCb(s="or", a="card", id=order.id),
        target=order.id,
    )


@admin_input("order_refund")
async def input_order_refund(ic: InputContext) -> bool:
    amount = parse_decimal(ic.text, minimum=Decimal("0.01"))
    if amount is None or amount != amount.quantize(Decimal("0.01")):
        return await ic.invalid(t("adm_hint_amount"))
    order_id = int(ic.data.get("target", 0))
    try:
        refunded = await OrderService(ic.session, ic.ctx.config, ic.ctx.fx).admin_refund(order_id, amount, ic.user.id)
    except RefundError as exc:
        return await ic.invalid(str(exc))
    await AuditService(ic.session).log(ic.user.id, "order_refund_partial", f"order:{order_id}", after=str(refunded))
    await ic.session.commit()
    order = await ic.session.get(Order, order_id)
    assert order is not None
    await ic.session.refresh(order)
    await _after_refund(ic.ctx, ic.session, order, refunded, ic.user)
    text, markup = await order_card(ic.ctx, ic.session, order)
    await ic.say(t("adm_refunded", amount=money(ic.ctx.config, refunded)) + "\n\n" + text, markup)
    return True


@router.callback_query(AdmCb.filter((F.s == "or") & (F.a == "unpy")), flags=ADMIN)
async def cb_not_placed(
    cb: CallbackQuery, callback_data: AdmCb, ctx: AppContext, session: AsyncSession, user: User
) -> None:
    event = await OrderService(session, ctx.config, ctx.fx).resolve_not_placed(callback_data.id, user.id)
    if event is None:
        await answer_cb(cb, t("adm_not_uncertain"), alert=True)
        return
    await AuditService(session).log(
        user.id, "order_uncertain_not_placed", f"order:{callback_data.id}", after=str(event.refund)
    )
    await session.commit()
    await answer_cb(cb, t("adm_refunded", amount=money(ctx.config, event.refund)))
    event.detail = "generic"
    await notify_order_event(ctx, event)
    order = await session.get(Order, callback_data.id)
    assert order is not None
    await session.refresh(order)
    text, markup = await order_card(ctx, session, order)
    await edit_or_send(cb, text, markup)


@router.callback_query(AdmCb.filter((F.s == "or") & (F.a == "upl")), flags=ADMIN)
async def cb_placed(cb: CallbackQuery, callback_data: AdmCb, state: FSMContext) -> None:
    await ask_input(
        cb,
        state,
        "order_placed",
        t("adm_ask_provider_id", id=callback_data.id),
        AdmCb(s="or", a="card", id=callback_data.id),
        target=callback_data.id,
    )


@admin_input("order_placed")
async def input_order_placed(ic: InputContext) -> bool:
    pid = parse_int(ic.text, minimum=1)
    if pid is None:
        return await ic.invalid(t("adm_hint_provider_id"))
    order_id = int(ic.data.get("target", 0))
    ok = await OrderService(ic.session, ic.ctx.config, ic.ctx.fx).resolve_placed(order_id, pid)
    if not ok:
        await ic.say(t("adm_not_uncertain"), back_kb(BACK))
        return True
    await AuditService(ic.session).log(
        ic.user.id, "order_uncertain_placed", f"order:{order_id}", after={"provider_order_id": pid}
    )
    await ic.session.commit()
    ic.ctx.wake("status_poller")
    order = await ic.session.get(Order, order_id)
    assert order is not None
    text, markup = await order_card(ic.ctx, ic.session, order)
    await ic.say(t("adm_saved") + "\n\n" + text, markup)
    return True
