"""/admin menu, dashboard, audit log and /audit ledger check."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.callbacks import AdmCb, StTkCb
from app.bot.routers.admin.common import ADMIN, SUPPORT
from app.bot.texts import Html, t
from app.bot.utils import PAGE_SIZE, answer_cb, edit_or_send, kb, kb_rows, nav_row, pages_count, reply
from app.bot.views import money
from app.context import AppContext
from app.db.enums import Role
from app.db.models import User
from app.services.audit import AuditService
from app.services.fx import FxUnavailableError
from app.services.settings import SettingsService
from app.services.stats import StatsService
from app.services.wallet import WalletService
from app.utils.money import to_decimal
from app.utils.text import truncate
from app.utils.timeutil import fmt_age, fmt_dt, utcnow

router = Router(name="admin_menu")


def admin_menu_kb(role: Role) -> InlineKeyboardMarkup:
    rows: list[list[tuple[str, AdmCb | StTkCb]]] = []
    if role.at_least(Role.ADMIN):
        rows += [
            [(t("adm_btn_dashboard"), AdmCb(s="dash")), (t("adm_btn_pricing"), AdmCb(s="pr"))],
            [(t("adm_btn_services"), AdmCb(s="sv")), (t("adm_btn_users"), AdmCb(s="us"))],
            [(t("adm_btn_orders"), AdmCb(s="or")), (t("adm_btn_payments"), AdmCb(s="py"))],
            [(t("adm_btn_support"), StTkCb(a="menu")), (t("adm_btn_broadcast"), AdmCb(s="bc"))],
            [(t("adm_btn_settings"), AdmCb(s="se")), (t("adm_btn_audit"), AdmCb(s="au"))],
        ]
    else:
        rows += [[(t("adm_btn_support"), StTkCb(a="menu")), (t("adm_btn_users"), AdmCb(s="us"))]]
    return kb(*rows)


@router.message(Command("admin"), flags=SUPPORT)
async def cmd_admin(message: Message, state: FSMContext, role: Role) -> None:
    await state.clear()
    await reply(message, t("admin_menu", role=role.value), admin_menu_kb(role))


@router.callback_query(AdmCb.filter(F.s == "m"), flags=SUPPORT)
async def cb_admin(cb: CallbackQuery, state: FSMContext, role: Role) -> None:
    await state.clear()
    await answer_cb(cb)
    await edit_or_send(cb, t("admin_menu", role=role.value), admin_menu_kb(role))


async def dashboard_text(ctx: AppContext, session: AsyncSession) -> str:
    stats = await StatsService(session, ctx.config.tz).dashboard()
    st = SettingsService(session, ctx.config)
    pb = await st.get("provider_balance")
    provider_balance = "—"
    if isinstance(pb, dict) and to_decimal(pb.get("balance")) is not None:
        inr = to_decimal(pb.get("balance")) or Decimal(0)
        try:
            shop_val = money(ctx.config, inr * await ctx.fx.inr_to_shop(session))
        except FxUnavailableError:
            shop_val = "—"
        provider_balance = f"₹{inr} (≈ {shop_val})"
    last_sync = await st.get_str("last_service_sync")
    snap = await st.fx_snapshot()
    manual = await st.fx_manual_rate()
    if await st.fx_mode() == "manual" and manual:
        fx_line = t("adm_fx_manual_line", rate=str(manual))
    elif snap:
        fx_line = t(
            "adm_fx_auto_line", rate=str(snap.usd_inr), source=snap.source, age=fmt_age(utcnow() - snap.updated_at)
        )
    else:
        fx_line = t("adm_fx_none_line")
    status_line = ", ".join(f"{k}: {v}" for k, v in sorted(stats.orders_by_status.items())) or "—"
    return t(
        "adm_dashboard",
        users_total=stats.users_total,
        users_today=stats.users_today,
        users_7d=stats.users_7d,
        active_7d=stats.active_7d,
        dep_today=money(ctx.config, stats.today.deposits),
        dep_7d=money(ctx.config, stats.week.deposits),
        dep_30d=money(ctx.config, stats.month.deposits),
        dep_all=money(ctx.config, stats.all.deposits),
        sales_today=money(ctx.config, stats.today.sales),
        sales_all=money(ctx.config, stats.all.sales),
        cost_all=money(ctx.config, stats.all.cost),
        profit_today=money(ctx.config, stats.today.profit),
        profit_all=money(ctx.config, stats.all.profit),
        statuses=status_line,
        provider_balance=provider_balance,
        open_tickets=stats.open_tickets,
        unmatched=stats.unmatched,
        last_sync=fmt_dt(datetime.fromisoformat(last_sync), ctx.config.tz) if last_sync else "never",
        fx=Html(fx_line),
    )


@router.callback_query(AdmCb.filter(F.s == "dash"), flags=ADMIN)
async def cb_dashboard(cb: CallbackQuery, ctx: AppContext, session: AsyncSession) -> None:
    await answer_cb(cb)
    text = await dashboard_text(ctx, session)
    await edit_or_send(cb, text, kb([(t("btn_refresh"), AdmCb(s="dash", a="r"))], [(t("btn_back"), AdmCb(s="m"))]))


@router.callback_query(AdmCb.filter((F.s == "au") & (F.a == "")), flags=ADMIN)
async def cb_audit_log(cb: CallbackQuery, callback_data: AdmCb, ctx: AppContext, session: AsyncSession) -> None:
    await answer_cb(cb)
    service = AuditService(session)
    _, total = await service.recent(0, 1)
    pages = pages_count(total, PAGE_SIZE)
    page = min(max(callback_data.page, 0), pages - 1)
    entries, _ = await service.recent(page * PAGE_SIZE, PAGE_SIZE)
    lines = [t("adm_audit_title", total=total)]
    for e in entries:
        actor = await session.get(User, e.actor_id) if e.actor_id else None
        lines.append(
            t(
                "adm_audit_line",
                date=fmt_dt(e.created_at, ctx.config.tz),
                actor=actor.display_name if actor else "system",
                action=e.action,
                target=e.target or "",
                after=truncate(str(e.after) if e.after is not None else "", 120),
            )
        )
    rows = [nav_row(page, pages, lambda p: AdmCb(s="au", page=p))]
    rows.append(kb([(t("adm_btn_ledger_check"), AdmCb(s="au", a="chk"))]).inline_keyboard[0])
    rows.append(kb([(t("btn_back"), AdmCb(s="m"))]).inline_keyboard[0])
    await edit_or_send(cb, "\n".join(lines), kb_rows(rows))


async def ledger_check_text(ctx: AppContext, session: AsyncSession) -> str:
    mismatches = await WalletService(session).audit()
    if not mismatches:
        return t("adm_ledger_ok")
    lines = [t("adm_ledger_bad", count=len(mismatches))]
    for m in mismatches[:30]:
        lines.append(
            t(
                "adm_ledger_line",
                tg_id=m.tg_id,
                balance=money(ctx.config, m.balance),
                ledger=money(ctx.config, m.ledger_sum),
            )
        )
    return "\n".join(lines)


@router.callback_query(AdmCb.filter((F.s == "au") & (F.a == "chk")), flags=ADMIN)
async def cb_ledger_check(cb: CallbackQuery, ctx: AppContext, session: AsyncSession) -> None:
    await answer_cb(cb)
    await edit_or_send(cb, await ledger_check_text(ctx, session), kb([(t("btn_back"), AdmCb(s="au"))]))


@router.message(Command("audit"), flags=ADMIN)
async def cmd_audit(message: Message, ctx: AppContext, session: AsyncSession) -> None:
    await reply(message, await ledger_check_text(ctx, session))
