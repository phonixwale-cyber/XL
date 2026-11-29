"""💳 Payments: networks (read-only addresses), limits, recent deposits, unmatched queue, daily totals."""

from __future__ import annotations

import contextlib
from decimal import Decimal

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.callbacks import AdmCb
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
from app.bot.views import money
from app.context import AppContext
from app.db.enums import LedgerType, Role, TransferStatus
from app.db.models import BalanceLedger, ChainTransfer, User, WatcherState
from app.payments.base import NETWORK_ASSETS, NETWORK_LABELS, IncomingTransfer
from app.payments.matcher import REASON_TEXT, MatchReason
from app.payments.processor import CreditError, PaymentProcessor
from app.payments.watcher import notify_outcome
from app.services.audit import AuditService
from app.services.settings import SettingsService
from app.services.stats import StatsService
from app.services.users import UserService
from app.utils.money import fmt_crypto
from app.utils.text import esc
from app.utils.timeutil import fmt_age, fmt_dt, utcnow

router = Router(name="admin_payments")
BACK = AdmCb(s="py")


async def payments_view(ctx: AppContext, session: AsyncSession) -> tuple[str, InlineKeyboardMarkup]:
    st = SettingsService(session, ctx.config)
    lines = [t("adm_payments_title")]
    addresses = {"trc20": ctx.config.trc20_address, "bep20": ctx.config.bep20_address, "ton": ctx.config.ton_address}
    totals = await StatsService(session, ctx.config.tz).network_totals(0)
    for name in ("trc20", "bep20", "ton"):
        state = await session.get(WatcherState, name)
        if ctx.network_enabled(name):
            status = t("adm_net_enabled")
            if state and state.failing_since:
                status = t("adm_net_failing", age=fmt_age(utcnow() - state.failing_since))
            elif state and state.last_success_at:
                status += t("adm_net_last_ok", age=fmt_age(utcnow() - state.last_success_at))
        elif name in ctx.network_issues:
            status = t("adm_net_issue", issue=ctx.network_issues[name])
        else:
            status = t("adm_net_disabled")
        count, amount = totals.get(name, (0, Decimal(0)))
        lines.append(
            t(
                "adm_net_line",
                label=NETWORK_LABELS[name],
                status=status,
                address=addresses[name] or "—",
                today=money(ctx.config, amount),
                count=count,
            )
        )
    unmatched = int(
        await session.scalar(
            select(func.count(ChainTransfer.id)).where(ChainTransfer.status == TransferStatus.UNMATCHED)
        )
        or 0
    )
    lines.append(
        t(
            "adm_payments_limits",
            min=money(ctx.config, await st.min_deposit()),
            expiry=await st.invoice_expiry_minutes(),
            unmatched=unmatched,
        )
    )
    markup = kb(
        [(t("adm_btn_min_deposit"), AdmCb(s="py", a="min")), (t("adm_btn_expiry"), AdmCb(s="py", a="exp"))],
        [
            (t("adm_btn_recent_deposits"), AdmCb(s="py", a="rec")),
            (t("adm_btn_unmatched", n=unmatched), AdmCb(s="py", a="um")),
        ],
        [(t("adm_btn_daily_totals"), AdmCb(s="py", a="daily"))],
        [(t("btn_back"), AdmCb(s="m"))],
    )
    return "\n".join(lines), markup


@router.callback_query(AdmCb.filter((F.s == "py") & (F.a == "")), flags=ADMIN)
async def cb_payments(cb: CallbackQuery, state: FSMContext, ctx: AppContext, session: AsyncSession) -> None:
    await state.clear()
    await answer_cb(cb)
    text, markup = await payments_view(ctx, session)
    await edit_or_send(cb, text, markup)


@router.callback_query(AdmCb.filter((F.s == "py") & F.a.in_({"min", "exp"})), flags=ADMIN)
async def cb_limit_prompt(cb: CallbackQuery, callback_data: AdmCb, state: FSMContext, ctx: AppContext) -> None:
    if callback_data.a == "min":
        await ask_input(cb, state, "min_deposit", t("adm_ask_min_deposit", currency=ctx.config.shop_currency), BACK)
    else:
        await ask_input(cb, state, "invoice_expiry", t("adm_ask_expiry"), BACK)


@admin_input("min_deposit")
async def input_min_deposit(ic: InputContext) -> bool:
    value = parse_decimal(ic.text, minimum=Decimal("0.01"), maximum=Decimal(100000))
    if value is None:
        return await ic.invalid(t("adm_hint_amount"))
    st = SettingsService(ic.session, ic.ctx.config)
    before = str(await st.min_deposit())
    await st.set_decimal("min_deposit", value)
    await AuditService(ic.session).log(ic.user.id, "min_deposit", "min_deposit", before=before, after=str(value))
    await ic.session.commit()
    text, markup = await payments_view(ic.ctx, ic.session)
    await ic.say(t("adm_saved") + "\n\n" + text, markup)
    return True


@admin_input("invoice_expiry")
async def input_invoice_expiry(ic: InputContext) -> bool:
    value = parse_int(ic.text, minimum=5, maximum=1440)
    if value is None:
        return await ic.invalid(t("adm_hint_minutes"))
    st = SettingsService(ic.session, ic.ctx.config)
    before = await st.invoice_expiry_minutes()
    await st.set("invoice_expiry_minutes", value)
    await AuditService(ic.session).log(
        ic.user.id, "invoice_expiry", "invoice_expiry_minutes", before=before, after=value
    )
    await ic.session.commit()
    text, markup = await payments_view(ic.ctx, ic.session)
    await ic.say(t("adm_saved") + "\n\n" + text, markup)
    return True


@router.callback_query(AdmCb.filter((F.s == "py") & (F.a == "rec")), flags=ADMIN)
async def cb_recent_deposits(cb: CallbackQuery, callback_data: AdmCb, ctx: AppContext, session: AsyncSession) -> None:
    total = int(
        await session.scalar(select(func.count(BalanceLedger.id)).where(BalanceLedger.type == LedgerType.DEPOSIT)) or 0
    )
    pages = pages_count(total)
    page = min(max(callback_data.page, 0), pages - 1)
    rows_db = (
        await session.execute(
            select(BalanceLedger, User)
            .join(User, User.id == BalanceLedger.user_id)
            .where(BalanceLedger.type == LedgerType.DEPOSIT)
            .order_by(BalanceLedger.id.desc())
            .offset(page * PAGE_SIZE)
            .limit(PAGE_SIZE)
        )
    ).all()
    await answer_cb(cb)
    lines = [t("adm_recent_deposits", total=total)]
    for entry, user in rows_db:
        lines.append(
            t(
                "adm_deposit_line",
                date=fmt_dt(entry.created_at, ctx.config.tz),
                amount=money(ctx.config, entry.amount),
                user=f"{user.display_name} ({user.tg_id})",
                ref=entry.reference or "—",
            )
        )
    markup = kb_rows([nav_row(page, pages, lambda p: AdmCb(s="py", a="rec", page=p)), [btn(t("btn_back"), BACK)]])
    await edit_or_send(cb, "\n".join(lines), markup)


@router.callback_query(AdmCb.filter((F.s == "py") & (F.a == "um")), flags=ADMIN)
async def cb_unmatched(cb: CallbackQuery, callback_data: AdmCb, ctx: AppContext, session: AsyncSession) -> None:
    cond = ChainTransfer.status == TransferStatus.UNMATCHED
    total = int(await session.scalar(select(func.count(ChainTransfer.id)).where(cond)) or 0)
    pages = pages_count(total)
    page = min(max(callback_data.page, 0), pages - 1)
    rows_db = (
        (
            await session.execute(
                select(ChainTransfer)
                .where(cond)
                .order_by(ChainTransfer.id.desc())
                .offset(page * PAGE_SIZE)
                .limit(PAGE_SIZE)
            )
        )
        .scalars()
        .all()
    )
    await answer_cb(cb)
    rows = [
        [
            btn(
                f"#{tr.id} · {fmt_crypto(tr.amount, 6)} {NETWORK_ASSETS.get(tr.network, '')} · {tr.network}",
                AdmCb(s="py", a="umc", id=tr.id),
            )
        ]
        for tr in rows_db
    ]
    rows.append(nav_row(page, pages, lambda p: AdmCb(s="py", a="um", page=p)))
    rows.append([btn(t("btn_back"), BACK)])
    await edit_or_send(cb, t("adm_unmatched_title", total=total) if total else t("adm_unmatched_empty"), kb_rows(rows))


async def unmatched_card(ctx: AppContext, tr: ChainTransfer) -> tuple[str, InlineKeyboardMarkup]:
    reason = tr.reason or "—"
    with contextlib.suppress(ValueError):
        reason = REASON_TEXT.get(MatchReason(tr.reason or ""), reason)
    text = t(
        "adm_unmatched_card",
        id=tr.id,
        network=NETWORK_LABELS.get(tr.network, tr.network),
        amount=fmt_crypto(tr.amount, 9),
        asset=NETWORK_ASSETS.get(tr.network, ""),
        sender=tr.from_address or "—",
        tx=tr.tx_id,
        time=fmt_dt(tr.block_time, ctx.config.tz),
        comment=tr.comment or "—",
        reason=reason,
        status=tr.status.value,
    )
    rows: list[list[tuple[str, AdmCb]]] = []
    if tr.status == TransferStatus.UNMATCHED:
        rows.append(
            [
                (t("adm_btn_credit_user"), AdmCb(s="py", a="umcr", id=tr.id)),
                (t("adm_btn_ignore"), AdmCb(s="py", a="umig", id=tr.id)),
            ]
        )
    rows.append([(t("btn_back"), AdmCb(s="py", a="um"))])
    return text, kb(*rows)


@router.callback_query(AdmCb.filter((F.s == "py") & (F.a == "umc")), flags=ADMIN)
async def cb_unmatched_card(
    cb: CallbackQuery, callback_data: AdmCb, state: FSMContext, ctx: AppContext, session: AsyncSession
) -> None:
    await state.clear()
    tr = await session.get(ChainTransfer, callback_data.id)
    if tr is None:
        await answer_cb(cb, t("not_found"), alert=True)
        return
    await answer_cb(cb)
    text, markup = await unmatched_card(ctx, tr)
    await edit_or_send(cb, text, markup)


@router.callback_query(AdmCb.filter((F.s == "py") & (F.a == "umig")), flags=ADMIN)
async def cb_unmatched_ignore(
    cb: CallbackQuery, callback_data: AdmCb, ctx: AppContext, session: AsyncSession, user: User
) -> None:
    ok = await PaymentProcessor(session, ctx.config, ctx.fx, ctx.prices).ignore(callback_data.id, user.id)
    if ok:
        await AuditService(session).log(user.id, "deposit_ignore", f"transfer:{callback_data.id}")
    await session.commit()
    await answer_cb(cb, t("adm_ignored") if ok else t("adm_not_unmatched"))
    tr = await session.get(ChainTransfer, callback_data.id)
    if tr is not None:
        text, markup = await unmatched_card(ctx, tr)
        await edit_or_send(cb, text, markup)


@router.callback_query(AdmCb.filter((F.s == "py") & (F.a == "umcr")), flags=ADMIN)
async def cb_unmatched_credit(
    cb: CallbackQuery, callback_data: AdmCb, state: FSMContext, session: AsyncSession
) -> None:
    tr = await session.get(ChainTransfer, callback_data.id)
    if tr is None or tr.status != TransferStatus.UNMATCHED:
        await answer_cb(cb, t("adm_not_unmatched"), alert=True)
        return
    await ask_input(cb, state, "um_user", t("adm_ask_credit_user"), AdmCb(s="py", a="umc", id=tr.id), target=tr.id)


@admin_input("um_user")
async def input_unmatched_user(ic: InputContext) -> bool:
    user = await UserService(ic.session, ic.ctx.config).find(ic.text)
    if user is None:
        return await ic.invalid(t("adm_user_not_found"))
    tr = await ic.session.get(ChainTransfer, int(ic.data.get("target", 0)))
    if tr is None:
        return True
    suggestion = "—"
    network = ic.ctx.networks.get(tr.network)
    if network is not None:
        try:
            rate = await ic.ctx.prices.rate_in_shop(ic.session, ic.ctx.fx, network.asset)
            suggestion = money(ic.ctx.config, (tr.amount * rate).quantize(Decimal("0.01")))
        except Exception:
            suggestion = "—"
    await ic.state.update_data(kind="um_amount", credit_user=user.id)
    await ic.say(
        t(
            "adm_ask_credit_amount",
            user=f"{user.display_name} ({user.tg_id})",
            suggestion=suggestion,
            currency=ic.ctx.config.shop_currency,
        )
    )
    return True


@admin_input("um_amount")
async def input_unmatched_amount(ic: InputContext) -> bool:
    amount = parse_decimal(ic.text, minimum=Decimal("0.01"), maximum=Decimal(100000))
    if amount is None or amount != amount.quantize(Decimal("0.01")):
        return await ic.invalid(t("adm_hint_amount"))
    tr = await ic.session.get(ChainTransfer, int(ic.data.get("target", 0)))
    user = await ic.session.get(User, int(ic.data.get("credit_user", 0)))
    if tr is None or user is None:
        return True
    try:
        outcome = await PaymentProcessor(ic.session, ic.ctx.config, ic.ctx.fx, ic.ctx.prices).manual_credit(
            tr.id, user, amount, ic.user.id
        )
    except CreditError as exc:
        await ic.session.rollback()
        await ic.say(t("staff_approve_failed", reason=str(exc)), back_kb(BACK))
        return True
    await AuditService(ic.session).log(
        ic.user.id, "deposit_manual_credit", f"transfer:{tr.id}", after={"user": user.tg_id, "amount": str(amount)}
    )
    await ic.session.commit()
    network = ic.ctx.networks.get(tr.network)
    if network is not None:
        transfer = IncomingTransfer(
            network=tr.network,
            tx_id=tr.tx_id,
            sub_index=tr.sub_index,
            to_address=tr.to_address,
            amount=tr.amount,
            block_time=tr.block_time,
            comment=tr.comment,
        )
        await notify_outcome(ic.ctx, network, transfer, outcome)
    else:
        await ic.ctx.notifier.to_user(
            user.tg_id,
            t(
                "deposit_manual_credit",
                amount=money(ic.ctx.config, amount),
                balance=money(ic.ctx.config, outcome.balance_after or Decimal(0)),
            ),
        )
    if ic.role == Role.ADMIN:
        await ic.ctx.notifier.to_owners(
            t(
                "adm_owner_balance_notice",
                admin=ic.user.display_name,
                amount=money(ic.ctx.config, amount),
                user=f"{user.display_name} ({user.tg_id})",
                reason=f"unmatched deposit #{tr.id}",
            )
        )
    await ic.say(
        t("adm_credited", amount=money(ic.ctx.config, amount), user=user.display_name), back_kb(AdmCb(s="py", a="um"))
    )
    return True


@router.callback_query(AdmCb.filter((F.s == "py") & (F.a == "daily")), flags=ADMIN)
async def cb_daily_totals(cb: CallbackQuery, ctx: AppContext, session: AsyncSession) -> None:
    await answer_cb(cb)
    stats = StatsService(session, ctx.config.tz)
    lines = [t("adm_daily_title")]
    for offset in range(0, -7, -1):
        totals = await stats.network_totals(offset)
        from app.utils.timeutil import local_day_bounds

        day = local_day_bounds(ctx.config.tz, offset)[0].astimezone(ctx.config.tz).strftime("%d %b")
        parts = [
            f"{NETWORK_ASSETS.get(n, n)}/{n}: {money(ctx.config, amt)} ({cnt})"
            for n, (cnt, amt) in sorted(totals.items())
        ]
        lines.append(f"<b>{esc(day)}</b>: {esc(', '.join(parts)) if parts else '—'}")
    await edit_or_send(cb, "\n".join(lines), back_kb(BACK))
