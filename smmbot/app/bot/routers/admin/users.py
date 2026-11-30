"""👥 Users: search, profile card with all data, balance edits, ban, history views, messages, notes, exports."""

from __future__ import annotations

import logging
from decimal import Decimal

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardMarkup
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.callbacks import AdmCb, StTkCb
from app.bot.routers.admin.common import (
    ADMIN,
    SUPPORT,
    InputContext,
    admin_input,
    ask_input,
    back_kb,
    parse_decimal,
)
from app.bot.texts import t
from app.bot.utils import PAGE_SIZE, answer_cb, btn, edit_or_send, kb, kb_rows, nav_row, pages_count
from app.bot.views import ORDER_EMOJI, TICKET_EMOJI, money
from app.context import AppContext
from app.db.enums import LedgerType, Role
from app.db.models import BalanceLedger, Order, Ticket, User
from app.services.audit import AuditService
from app.services.exports import EXPORT_KINDS, export
from app.services.users import UserService
from app.services.wallet import InsufficientFundsError, WalletService
from app.utils.text import esc, truncate
from app.utils.timeutil import fmt_dt, utcnow

log = logging.getLogger(__name__)
router = Router(name="admin_users")
BACK = AdmCb(s="us")
MAX_BALANCE_EDIT = Decimal(100000)


@router.callback_query(AdmCb.filter((F.s == "us") & (F.a == "")), flags=SUPPORT)
async def cb_users(cb: CallbackQuery, state: FSMContext, role: Role) -> None:
    await state.clear()
    await answer_cb(cb)
    rows: list[list[tuple[str, AdmCb]]] = [[(t("adm_btn_find_user"), AdmCb(s="us", a="find"))]]
    if role.at_least(Role.ADMIN):
        rows.append([(t(f"adm_export_{k}"), AdmCb(s="us", a="exp", v=k)) for k in EXPORT_KINDS[:2]])
        rows.append([(t(f"adm_export_{k}"), AdmCb(s="us", a="exp", v=k)) for k in EXPORT_KINDS[2:]])
    rows.append([(t("btn_back"), AdmCb(s="m"))])
    await edit_or_send(cb, t("adm_users"), kb(*rows))


@router.callback_query(AdmCb.filter((F.s == "us") & (F.a == "find")), flags=SUPPORT)
async def cb_find_user(cb: CallbackQuery, state: FSMContext) -> None:
    await ask_input(cb, state, "user_find", t("adm_ask_user_find"), BACK)


@admin_input("user_find", role=Role.SUPPORT)
async def input_user_find(ic: InputContext) -> bool:
    user = await UserService(ic.session, ic.ctx.config).find(ic.text)
    if user is None:
        return await ic.invalid(t("adm_user_not_found"))
    text, markup = await user_card(ic.ctx, ic.session, user, ic.role)
    await ic.say(text, markup)
    return True


async def user_card(
    ctx: AppContext, session: AsyncSession, user: User, viewer_role: Role
) -> tuple[str, InlineKeyboardMarkup]:
    orders = int(await session.scalar(select(func.count(Order.id)).where(Order.user_id == user.id)) or 0)
    tickets = int(await session.scalar(select(func.count(Ticket.id)).where(Ticket.user_id == user.id)) or 0)
    referrals = await UserService(session, ctx.config).referral_count(user.id)
    referrer = await session.get(User, user.referrer_id) if user.referrer_id else None
    text = t(
        "adm_user_card",
        id=user.id,
        tg_id=user.tg_id,
        name=user.display_name,
        username=f"@{user.username}" if user.username else "—",
        language=user.language,
        role=user.role.value,
        balance=money(ctx.config, user.balance),
        deposited=money(ctx.config, user.total_deposited),
        spent=money(ctx.config, user.total_spent),
        orders=orders,
        tickets=tickets,
        referrals=referrals,
        referrer=f"{referrer.display_name} ({referrer.tg_id})" if referrer else "—",
        banned=t("adm_banned_yes", reason=user.ban_reason or "—") if user.is_banned else t("adm_no_word"),
        blocked=t("adm_yes_word") if user.bot_blocked else t("adm_no_word"),
        created=fmt_dt(user.created_at, ctx.config.tz),
        seen=fmt_dt(user.last_seen_at, ctx.config.tz),
        notes=truncate(user.staff_notes or "—", 800),
    )
    rows: list[list[tuple[str, AdmCb | StTkCb]]] = []
    if viewer_role.at_least(Role.ADMIN):
        rows.append(
            [
                (t("adm_btn_add_balance"), AdmCb(s="us", a="add", id=user.id)),
                (t("adm_btn_sub_balance"), AdmCb(s="us", a="sub", id=user.id)),
            ]
        )
        if user.is_banned:
            rows.append([(t("adm_btn_unban"), AdmCb(s="us", a="unban", id=user.id))])
        elif user.role == Role.USER:
            rows.append([(t("adm_btn_ban"), AdmCb(s="us", a="ban", id=user.id))])
        rows.append(
            [
                (t("adm_btn_message"), AdmCb(s="us", a="msg", id=user.id)),
                (t("adm_btn_notes"), AdmCb(s="us", a="note", id=user.id)),
            ]
        )
    rows.append(
        [
            (t("adm_btn_user_orders"), AdmCb(s="us", a="ords", id=user.id)),
            (t("adm_btn_user_deposits"), AdmCb(s="us", a="deps", id=user.id)),
        ]
    )
    rows.append(
        [
            (t("adm_btn_user_tickets"), AdmCb(s="us", a="tks", id=user.id)),
            (t("adm_btn_user_ledger"), AdmCb(s="us", a="led", id=user.id)),
        ]
    )
    rows.append([(t("btn_back"), BACK)])
    return text, kb(*rows)


@router.callback_query(AdmCb.filter((F.s == "us") & (F.a == "card")), flags=SUPPORT)
async def cb_user_card(
    cb: CallbackQuery, callback_data: AdmCb, state: FSMContext, ctx: AppContext, session: AsyncSession, role: Role
) -> None:
    await state.clear()
    user = await session.get(User, callback_data.id)
    if user is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    await answer_cb(cb)
    text, markup = await user_card(ctx, session, user, role)
    await edit_or_send(cb, text, markup)


# ---------------------------------------------------------------- history views (read-only for support)
async def _history(cb: CallbackQuery, callback_data: AdmCb, ctx: AppContext, session: AsyncSession, kind: str) -> None:
    user = await session.get(User, callback_data.id)
    if user is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    await answer_cb(cb)
    model: type[Order] | type[Ticket] | type[BalanceLedger]
    conds: list[object]
    if kind == "ords":
        model, conds = Order, [Order.user_id == user.id]
    elif kind == "tks":
        model, conds = Ticket, [Ticket.user_id == user.id]
    else:
        model = BalanceLedger
        conds = [BalanceLedger.user_id == user.id]
        if kind == "deps":
            conds.append(BalanceLedger.type == LedgerType.DEPOSIT)
    total = int(await session.scalar(select(func.count(model.id)).where(*conds)) or 0)  # type: ignore[arg-type]
    pages = pages_count(total)
    page = min(max(callback_data.page, 0), pages - 1)
    rows_db = (
        (
            await session.execute(
                select(model).where(*conds).order_by(model.id.desc()).offset(page * PAGE_SIZE).limit(PAGE_SIZE)  # type: ignore[arg-type]
            )
        )
        .scalars()
        .all()
    )
    lines = [t(f"adm_history_{kind}", name=user.display_name, total=total)]
    buttons = []
    for row in rows_db:
        if isinstance(row, Order):
            lines.append(
                t(
                    "adm_order_line",
                    emoji=ORDER_EMOJI[row.status],
                    id=row.id,
                    name=truncate(row.service_name, 30),
                    quantity=row.quantity,
                    charge=money(ctx.config, row.charge),
                    date=fmt_dt(row.created_at, ctx.config.tz),
                )
            )
            buttons.append([btn(f"#{row.id}", AdmCb(s="or", a="card", id=row.id))])
        elif isinstance(row, Ticket):
            lines.append(
                t(
                    "adm_ticket_line",
                    emoji=TICKET_EMOJI[row.status],
                    id=row.id,
                    category=t(f"ticket_cat_{row.category.value}"),
                    date=fmt_dt(row.created_at, ctx.config.tz),
                )
            )
            buttons.append([btn(f"🎫 #{row.id}", StTkCb(a="v", id=row.id))])
        elif isinstance(row, BalanceLedger):
            lines.append(
                t(
                    "adm_ledger_entry",
                    date=fmt_dt(row.created_at, ctx.config.tz),
                    type=row.type.value,
                    amount=money(ctx.config, row.amount),
                    after=money(ctx.config, row.balance_after),
                    comment=truncate(row.comment or row.reference or "", 50),
                )
            )
    nav = nav_row(page, pages, lambda p: AdmCb(s="us", a=kind, id=user.id, page=p))
    markup = kb_rows([*buttons[:8], nav, [btn(t("btn_back"), AdmCb(s="us", a="card", id=user.id))]])
    await edit_or_send(cb, "\n".join(lines), markup)


@router.callback_query(AdmCb.filter((F.s == "us") & F.a.in_({"ords", "deps", "tks", "led"})), flags=SUPPORT)
async def cb_user_history(cb: CallbackQuery, callback_data: AdmCb, ctx: AppContext, session: AsyncSession) -> None:
    await _history(cb, callback_data, ctx, session, callback_data.a)


# ---------------------------------------------------------------- balance edits
@router.callback_query(AdmCb.filter((F.s == "us") & F.a.in_({"add", "sub"})), flags=ADMIN)
async def cb_balance_edit(
    cb: CallbackQuery, callback_data: AdmCb, state: FSMContext, ctx: AppContext, session: AsyncSession
) -> None:
    user = await session.get(User, callback_data.id)
    if user is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    key = "adm_ask_add_amount" if callback_data.a == "add" else "adm_ask_sub_amount"
    await ask_input(
        cb,
        state,
        "bal_amount",
        t(key, name=user.display_name, balance=money(ctx.config, user.balance), currency=ctx.config.shop_currency),
        AdmCb(s="us", a="card", id=user.id),
        target=user.id,
        op=callback_data.a,
    )


@admin_input("bal_amount")
async def input_balance_amount(ic: InputContext) -> bool:
    amount = parse_decimal(ic.text, minimum=Decimal("0.01"), maximum=MAX_BALANCE_EDIT)
    if amount is None or amount != amount.quantize(Decimal("0.01")):
        return await ic.invalid(t("adm_hint_amount"))
    await ic.state.update_data(kind="bal_reason", amount=str(amount))
    await ic.say(t("adm_ask_reason"))
    return True


@admin_input("bal_reason")
async def input_balance_reason(ic: InputContext) -> bool:
    reason = ic.text
    if not reason or len(reason) > 300:
        return await ic.invalid(t("adm_hint_reason"))
    user = await ic.session.get(User, int(ic.data.get("target", 0)))
    if user is None:
        await ic.say(t("not_found"))
        return True
    amount = Decimal(str(ic.data.get("amount")))
    op = ic.data.get("op")
    wallet = WalletService(ic.session)
    before = user.balance
    try:
        if op == "add":
            res = await wallet.credit(
                user.id,
                amount,
                LedgerType.ADMIN_CREDIT,
                actor_id=ic.user.id,
                comment=reason,
                reference=f"admin:{ic.user.tg_id}",
            )
        else:
            res = await wallet.debit(
                user.id,
                amount,
                LedgerType.ADMIN_DEBIT,
                actor_id=ic.user.id,
                comment=reason,
                reference=f"admin:{ic.user.tg_id}",
            )
    except InsufficientFundsError as exc:
        await ic.state.clear()
        await ic.say(
            t("adm_insufficient", balance=money(ic.ctx.config, exc.balance)),
            back_kb(AdmCb(s="us", a="card", id=user.id)),
        )
        return True
    assert res is not None
    await AuditService(ic.session).log(
        ic.user.id,
        f"balance_{op}",
        f"user:{user.tg_id}",
        before=str(before),
        after={"balance": str(res.balance_after), "amount": str(amount), "reason": reason},
    )
    await ic.session.commit()
    await ic.session.refresh(user)
    cur = ic.ctx.config.shop_currency
    signed = money(ic.ctx.config, amount if op == "add" else -amount)
    await ic.ctx.notifier.to_user(
        user.tg_id,
        t("adm_user_balance_notice", amount=signed, reason=reason, balance=money(ic.ctx.config, res.balance_after)),
    )
    if ic.role == Role.ADMIN:
        await ic.ctx.notifier.to_owners(
            t(
                "adm_owner_balance_notice",
                admin=ic.user.display_name,
                amount=signed,
                user=f"{user.display_name} ({user.tg_id})",
                reason=reason,
            )
        )
    log.info("Balance %s %s %s for user %s by %s", op, amount, cur, user.tg_id, ic.user.tg_id)
    text, markup = await user_card(ic.ctx, ic.session, user, ic.role)
    await ic.say(t("adm_balance_done", amount=signed) + "\n\n" + text, markup)
    return True


# ---------------------------------------------------------------- ban / unban
@router.callback_query(AdmCb.filter((F.s == "us") & (F.a == "ban")), flags=ADMIN)
async def cb_ban(cb: CallbackQuery, callback_data: AdmCb, state: FSMContext, session: AsyncSession) -> None:
    user = await session.get(User, callback_data.id)
    if user is None or user.role != Role.USER:
        await answer_cb(cb, t("adm_cannot_ban_staff"), alert=True)
        return
    await ask_input(
        cb,
        state,
        "ban_reason",
        t("adm_ask_ban_reason", name=user.display_name),
        AdmCb(s="us", a="card", id=user.id),
        target=user.id,
    )


@admin_input("ban_reason")
async def input_ban_reason(ic: InputContext) -> bool:
    if not ic.text or len(ic.text) > 300:
        return await ic.invalid(t("adm_hint_reason"))
    user = await ic.session.get(User, int(ic.data.get("target", 0)))
    if user is None or user.role != Role.USER:
        await ic.say(t("adm_cannot_ban_staff"))
        return True
    await UserService(ic.session, ic.ctx.config).set_ban(user, True, ic.text)
    await AuditService(ic.session).log(ic.user.id, "user_ban", f"user:{user.tg_id}", after={"reason": ic.text})
    await ic.session.commit()
    text, markup = await user_card(ic.ctx, ic.session, user, ic.role)
    await ic.say(t("adm_banned_done") + "\n\n" + text, markup)
    return True


@router.callback_query(AdmCb.filter((F.s == "us") & (F.a == "unban")), flags=ADMIN)
async def cb_unban(
    cb: CallbackQuery, callback_data: AdmCb, ctx: AppContext, session: AsyncSession, user: User, role: Role
) -> None:
    target = await session.get(User, callback_data.id)
    if target is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    await UserService(session, ctx.config).set_ban(target, False, None)
    await AuditService(session).log(user.id, "user_unban", f"user:{target.tg_id}")
    await session.commit()
    await answer_cb(cb, t("adm_unbanned_done"))
    text, markup = await user_card(ctx, session, target, role)
    await edit_or_send(cb, text, markup)


# ---------------------------------------------------------------- message / notes
@router.callback_query(AdmCb.filter((F.s == "us") & F.a.in_({"msg", "note"})), flags=ADMIN)
async def cb_message_or_note(cb: CallbackQuery, callback_data: AdmCb, state: FSMContext, session: AsyncSession) -> None:
    user = await session.get(User, callback_data.id)
    if user is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    kind, key = ("user_msg", "adm_ask_message") if callback_data.a == "msg" else ("user_note", "adm_ask_note")
    await ask_input(
        cb, state, kind, t(key, name=user.display_name), AdmCb(s="us", a="card", id=user.id), target=user.id
    )


@admin_input("user_msg")
async def input_user_message(ic: InputContext) -> bool:
    if not ic.text or len(ic.text) > 3500:
        return await ic.invalid(t("adm_hint_text"))
    user = await ic.session.get(User, int(ic.data.get("target", 0)))
    if user is None:
        return True
    sent = await ic.ctx.notifier.to_user(user.tg_id, t("adm_message_to_user", text=ic.text))
    await AuditService(ic.session).log(ic.user.id, "user_message", f"user:{user.tg_id}", after={"text": ic.text[:500]})
    await ic.session.commit()
    await ic.say(
        t("adm_message_sent") if sent else t("adm_message_failed"), back_kb(AdmCb(s="us", a="card", id=user.id))
    )
    return True


@admin_input("user_note")
async def input_user_note(ic: InputContext) -> bool:
    if len(ic.text) > 2000:
        return await ic.invalid(t("adm_hint_text"))
    user = await ic.session.get(User, int(ic.data.get("target", 0)))
    if user is None:
        return True
    stamp = f"[{utcnow().strftime('%Y-%m-%d')} {ic.user.display_name}] "
    if ic.text.lower() in {"-", "clear"}:
        user.staff_notes = None
    else:
        user.staff_notes = ((user.staff_notes + "\n") if user.staff_notes else "") + stamp + ic.text
        user.staff_notes = user.staff_notes[-4000:]
    await AuditService(ic.session).log(ic.user.id, "user_note", f"user:{user.tg_id}", after={"note": ic.text[:500]})
    await ic.session.commit()
    text, markup = await user_card(ic.ctx, ic.session, user, ic.role)
    await ic.say(t("adm_saved") + "\n\n" + text, markup)
    return True


# ---------------------------------------------------------------- exports
@router.callback_query(AdmCb.filter((F.s == "us") & (F.a == "exp")), flags=ADMIN)
async def cb_export(
    cb: CallbackQuery, callback_data: AdmCb, ctx: AppContext, session: AsyncSession, user: User
) -> None:
    if callback_data.v not in EXPORT_KINDS:
        await answer_cb(cb, t("expired_button"))
        return
    await answer_cb(cb, t("adm_export_started"))
    data = await export(session, callback_data.v)
    await AuditService(session).log(user.id, "export", callback_data.v)
    await session.commit()
    name = f"{callback_data.v}-{utcnow().strftime('%Y%m%d-%H%M')}.csv"
    if cb.bot is not None:
        await cb.bot.send_document(
            cb.from_user.id, BufferedInputFile(data, name), caption=esc(t("adm_export_caption", kind=callback_data.v))
        )
