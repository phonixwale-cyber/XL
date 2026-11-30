"""⚙️ Settings: maintenance, texts, referral, thresholds, notifications, resume ordering, staff (owner only)."""

from __future__ import annotations

import logging
from decimal import Decimal

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.callbacks import AdmCb
from app.bot.commands import set_staff_commands
from app.bot.routers.admin.common import (
    ADMIN,
    OWNER,
    InputContext,
    admin_input,
    ask_input,
    parse_decimal,
    parse_int,
)
from app.bot.texts import t
from app.bot.utils import answer_cb, btn, edit_or_send, kb, kb_rows
from app.context import AppContext
from app.db.enums import Role
from app.db.models import User
from app.services.audit import AuditService
from app.services.settings import SettingsService
from app.services.users import UserService

log = logging.getLogger(__name__)
router = Router(name="admin_settings")
BACK = AdmCb(s="se")
NOTIFY_KINDS = ("deposits", "orders", "tickets")
TEXT_KEYS = {"wel": "welcome_text", "hlp": "help_text", "faq": "faq_text"}


def onoff(value: bool) -> str:
    return "✅ on" if value else "⛔ off"


async def settings_view(ctx: AppContext, session: AsyncSession, role: Role) -> tuple[str, InlineKeyboardMarkup]:
    st = SettingsService(session, ctx.config)
    paused, reason = await st.ordering_paused()
    notify = {k: await st.notify_enabled(k) for k in NOTIFY_KINDS}
    text = t(
        "adm_settings",
        maintenance=onoff(await st.maintenance()),
        referral=onoff(await st.referral_enabled()),
        percent=str(await st.referral_percent()),
        low=str(await st.low_balance_threshold()),
        autoclose=await st.ticket_autoclose_hours(),
        ordering=t("adm_ordering_paused", reason=reason or "?") if paused else t("adm_ordering_active"),
        n_deposits=onoff(notify["deposits"]),
        n_orders=onoff(notify["orders"]),
        n_tickets=onoff(notify["tickets"]),
    )
    rows: list[list[tuple[str, AdmCb]]] = [
        [(t("adm_btn_maintenance"), AdmCb(s="se", a="mnt"))],
        [
            (t("adm_btn_welcome"), AdmCb(s="se", a="wel")),
            (t("adm_btn_help_text"), AdmCb(s="se", a="hlp")),
            (t("adm_btn_faq_text"), AdmCb(s="se", a="faq")),
        ],
        [(t("adm_btn_referral"), AdmCb(s="se", a="ref")), (t("adm_btn_referral_percent"), AdmCb(s="se", a="refp"))],
        [(t("adm_btn_low_balance"), AdmCb(s="se", a="low")), (t("adm_btn_autoclose"), AdmCb(s="se", a="acl"))],
        [(t(f"adm_btn_notify_{k}"), AdmCb(s="se", a="nt", v=k)) for k in NOTIFY_KINDS],
    ]
    if paused:
        rows.append([(t("adm_btn_resume"), AdmCb(s="se", a="resume"))])
    if role == Role.OWNER:
        rows.append([(t("adm_btn_staff"), AdmCb(s="se", a="staff"))])
    rows.append([(t("btn_back"), AdmCb(s="m"))])
    return text, kb(*rows)


@router.callback_query(AdmCb.filter((F.s == "se") & (F.a == "")), flags=ADMIN)
async def cb_settings(cb: CallbackQuery, state: FSMContext, ctx: AppContext, session: AsyncSession, role: Role) -> None:
    await state.clear()
    await answer_cb(cb)
    text, markup = await settings_view(ctx, session, role)
    await edit_or_send(cb, text, markup)


async def _toggle(
    cb: CallbackQuery, ctx: AppContext, session: AsyncSession, user: User, role: Role, key: str, default: bool
) -> None:
    st = SettingsService(session, ctx.config)
    value = not await st.get_bool(key, default)
    await st.set(key, value)
    await AuditService(session).log(user.id, f"toggle_{key}", key, after=value)
    await session.commit()
    await answer_cb(cb, t("adm_saved"))
    text, markup = await settings_view(ctx, session, role)
    await edit_or_send(cb, text, markup)


@router.callback_query(AdmCb.filter((F.s == "se") & (F.a == "mnt")), flags=ADMIN)
async def cb_maintenance(cb: CallbackQuery, ctx: AppContext, session: AsyncSession, user: User, role: Role) -> None:
    await _toggle(cb, ctx, session, user, role, "maintenance", False)


@router.callback_query(AdmCb.filter((F.s == "se") & (F.a == "ref")), flags=ADMIN)
async def cb_referral(cb: CallbackQuery, ctx: AppContext, session: AsyncSession, user: User, role: Role) -> None:
    await _toggle(cb, ctx, session, user, role, "referral_enabled", False)


@router.callback_query(AdmCb.filter((F.s == "se") & (F.a == "nt")), flags=ADMIN)
async def cb_notify(
    cb: CallbackQuery, callback_data: AdmCb, ctx: AppContext, session: AsyncSession, user: User, role: Role
) -> None:
    if callback_data.v not in NOTIFY_KINDS:
        await answer_cb(cb, t("expired_button"))
        return
    await _toggle(cb, ctx, session, user, role, f"notify_{callback_data.v}", True)


@router.callback_query(AdmCb.filter((F.s == "se") & (F.a == "resume")), flags=ADMIN)
async def cb_resume(cb: CallbackQuery, ctx: AppContext, session: AsyncSession, user: User, role: Role) -> None:
    await SettingsService(session, ctx.config).resume_ordering()
    await AuditService(session).log(user.id, "ordering_resume", "ordering")
    await session.commit()
    ctx.wake("order_submitter")
    await answer_cb(cb, t("adm_ordering_resumed"))
    text, markup = await settings_view(ctx, session, role)
    await edit_or_send(cb, text, markup)


PROMPTS = {
    "wel": ("set_text", "adm_ask_welcome"),
    "hlp": ("set_text", "adm_ask_help"),
    "faq": ("set_text", "adm_ask_faq"),
    "refp": ("ref_percent", "adm_ask_ref_percent"),
    "low": ("low_balance", "adm_ask_low_balance"),
    "acl": ("autoclose", "adm_ask_autoclose"),
}


@router.callback_query(AdmCb.filter((F.s == "se") & F.a.in_(set(PROMPTS))), flags=ADMIN)
async def cb_prompt(cb: CallbackQuery, callback_data: AdmCb, state: FSMContext) -> None:
    kind, key = PROMPTS[callback_data.a]
    await ask_input(cb, state, kind, t(key), BACK, text_key=TEXT_KEYS.get(callback_data.a, ""))


async def _back_to_settings(ic: InputContext) -> None:
    text, markup = await settings_view(ic.ctx, ic.session, ic.role)
    await ic.say(t("adm_saved") + "\n\n" + text, markup)


@admin_input("set_text")
async def input_text_setting(ic: InputContext) -> bool:
    key = str(ic.data.get("text_key"))
    if key not in TEXT_KEYS.values():
        return True
    html = ic.message.html_text if ic.message.text else ""
    if ic.text.lower() in {"-", "default", "reset"}:
        value: str | None = None
    else:
        if not html or len(html) > 3500:
            return await ic.invalid(t("adm_hint_text"))
        # Validate the HTML by sending a preview; Telegram rejects malformed markup.
        try:
            await ic.ctx.bot.send_message(ic.message.chat.id, t("adm_text_preview") + "\n\n" + html)
        except TelegramBadRequest as exc:
            return await ic.invalid(t("adm_hint_html", error=exc.message[:200]))
        value = html
    st = SettingsService(ic.session, ic.ctx.config)
    await st.set(key, value)
    await AuditService(ic.session).log(ic.user.id, f"text_{key}", key, after=(value or "default")[:500])
    await ic.session.commit()
    await _back_to_settings(ic)
    return True


@admin_input("ref_percent")
async def input_ref_percent(ic: InputContext) -> bool:
    value = parse_decimal(ic.text, minimum=Decimal(0), maximum=Decimal(50))
    if value is None:
        return await ic.invalid(t("adm_hint_ref_percent"))
    await SettingsService(ic.session, ic.ctx.config).set_decimal("referral_percent", value)
    await AuditService(ic.session).log(ic.user.id, "referral_percent", "referral_percent", after=str(value))
    await ic.session.commit()
    await _back_to_settings(ic)
    return True


@admin_input("low_balance")
async def input_low_balance(ic: InputContext) -> bool:
    value = parse_decimal(ic.text, minimum=Decimal(0), maximum=Decimal(10_000_000))
    if value is None:
        return await ic.invalid(t("adm_hint_amount"))
    await SettingsService(ic.session, ic.ctx.config).set_decimal("low_balance_threshold", value)
    await AuditService(ic.session).log(ic.user.id, "low_balance_threshold", "low_balance_threshold", after=str(value))
    await ic.session.commit()
    await _back_to_settings(ic)
    return True


@admin_input("autoclose")
async def input_autoclose(ic: InputContext) -> bool:
    value = parse_int(ic.text, minimum=1, maximum=24 * 60)
    if value is None:
        return await ic.invalid(t("adm_hint_hours"))
    await SettingsService(ic.session, ic.ctx.config).set("ticket_autoclose_hours", value)
    await AuditService(ic.session).log(ic.user.id, "ticket_autoclose_hours", "ticket_autoclose_hours", after=value)
    await ic.session.commit()
    await _back_to_settings(ic)
    return True


# ---------------------------------------------------------------- staff management (owner only)
async def staff_view(ctx: AppContext, session: AsyncSession) -> tuple[str, InlineKeyboardMarkup]:
    staff = await UserService(session, ctx.config).staff()
    lines = [t("adm_staff_title")]
    rows = []
    for member in staff:
        lines.append(t("adm_staff_line", role=member.role.value, name=member.display_name, tg_id=member.tg_id))
        if member.role != Role.OWNER:
            rows.append(
                [btn(t("adm_btn_remove_staff", name=member.display_name[:24]), AdmCb(s="se", a="strm", id=member.id))]
            )
    rows.append(
        [btn(t("adm_btn_add_admin"), AdmCb(s="se", a="sta")), btn(t("adm_btn_add_support"), AdmCb(s="se", a="sts"))]
    )
    rows.append([btn(t("btn_back"), BACK)])
    return "\n".join(lines), kb_rows(rows)


@router.callback_query(AdmCb.filter((F.s == "se") & (F.a == "staff")), flags=OWNER)
async def cb_staff(cb: CallbackQuery, state: FSMContext, ctx: AppContext, session: AsyncSession) -> None:
    await state.clear()
    await answer_cb(cb)
    text, markup = await staff_view(ctx, session)
    await edit_or_send(cb, text, markup)


@router.callback_query(AdmCb.filter((F.s == "se") & F.a.in_({"sta", "sts"})), flags=OWNER)
async def cb_staff_add(cb: CallbackQuery, callback_data: AdmCb, state: FSMContext) -> None:
    role = Role.ADMIN if callback_data.a == "sta" else Role.SUPPORT
    await ask_input(
        cb, state, "staff_add", t("adm_ask_staff_id", role=role.value), AdmCb(s="se", a="staff"), new_role=role.value
    )


@admin_input("staff_add", role=Role.OWNER)
async def input_staff_add(ic: InputContext) -> bool:
    tg_id = parse_int(ic.text, minimum=1)
    if tg_id is None:
        return await ic.invalid(t("adm_hint_tg_id"))
    if ic.ctx.config.is_owner(tg_id):
        return await ic.invalid(t("adm_hint_already_owner"))
    role = Role(str(ic.data.get("new_role", Role.SUPPORT.value)))
    member = await UserService(ic.session, ic.ctx.config).set_role(tg_id, role)
    member.is_banned = False
    await AuditService(ic.session).log(ic.user.id, "staff_add", f"user:{tg_id}", after=role.value)
    await ic.session.commit()
    await set_staff_commands(ic.ctx.bot, tg_id, role)
    await ic.ctx.notifier.to_user(tg_id, t("adm_staff_welcome", role=role.value))
    text, markup = await staff_view(ic.ctx, ic.session)
    await ic.say(t("adm_saved") + "\n\n" + text, markup)
    return True


@router.callback_query(AdmCb.filter((F.s == "se") & (F.a == "strm")), flags=OWNER)
async def cb_staff_remove(
    cb: CallbackQuery, callback_data: AdmCb, ctx: AppContext, session: AsyncSession, user: User
) -> None:
    member = await session.get(User, callback_data.id)
    if member is None or member.role == Role.OWNER or ctx.config.is_owner(member.tg_id):
        await answer_cb(cb, t("adm_cannot_remove_owner"), alert=True)
        return
    before = member.role.value
    member.role = Role.USER
    await AuditService(session).log(user.id, "staff_remove", f"user:{member.tg_id}", before=before, after="user")
    await session.commit()
    await set_staff_commands(ctx.bot, member.tg_id, Role.USER)
    await answer_cb(cb, t("adm_saved"))
    text, markup = await staff_view(ctx, session)
    await edit_or_send(cb, text, markup)
