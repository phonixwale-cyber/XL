"""/start, /menu, /help, /cancel, balance, profile, referral, FAQ — work from ANY state."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.callbacks import MenuCb
from app.bot.texts import all_labels, t
from app.bot.utils import answer_cb, edit_or_send, main_menu_kb, reply
from app.bot.views import balance_view, faq_text, help_keyboard, help_text, profile_view, welcome_text
from app.context import AppContext
from app.db.enums import Role
from app.db.models import User
from app.services.settings import SettingsService
from app.services.users import UserService

router = Router(name="common")


@router.message(CommandStart())
async def cmd_start(
    message: Message,
    command: CommandObject,
    state: FSMContext,
    ctx: AppContext,
    session: AsyncSession,
    user: User,
    role: Role,
    user_created: bool,
) -> None:
    await state.clear()
    args = (command.args or "").strip()
    if args.startswith("ref_") and user_created:
        ref = args[4:]
        if ref.isdigit():
            await UserService(session, ctx.config).set_referrer(user, int(ref))
    if args.startswith("ticket_"):
        ticket_id = args[7:]
        if role.at_least(Role.SUPPORT) and ticket_id.isdigit():
            from app.bot.routers.support_staff import show_staff_ticket

            await show_staff_ticket(message, ctx, session, user, int(ticket_id))
            return
        await reply(message, t("staff_ticket_deeplink_only"), main_menu_kb())
        return
    await reply(message, await welcome_text(session, ctx.config, user), main_menu_kb())


@router.message(Command("menu"))
async def cmd_menu(message: Message, state: FSMContext) -> None:
    await state.clear()
    await reply(message, t("main_menu"), main_menu_kb())


@router.callback_query(MenuCb.filter(F.a == "home"))
async def cb_home(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await answer_cb(cb)
    if cb.bot is not None:
        await cb.bot.send_message(cb.from_user.id, t("main_menu"), reply_markup=main_menu_kb())


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    had_state = await state.get_state() is not None
    await state.clear()
    await reply(message, t("cancelled") if had_state else t("nothing_to_cancel"), main_menu_kb())


@router.message(Command("help"))
@router.message(F.text.in_(all_labels("btn_help")))
async def cmd_help(message: Message, state: FSMContext, ctx: AppContext, session: AsyncSession) -> None:
    await state.clear()
    await reply(message, await help_text(session, ctx.config), await help_keyboard(session, ctx.config))


@router.callback_query(MenuCb.filter(F.a == "help"))
async def cb_help(cb: CallbackQuery, ctx: AppContext, session: AsyncSession) -> None:
    await answer_cb(cb)
    await edit_or_send(cb, await help_text(session, ctx.config), await help_keyboard(session, ctx.config))


@router.callback_query(MenuCb.filter(F.a == "faq"))
async def cb_faq(cb: CallbackQuery, ctx: AppContext, session: AsyncSession) -> None:
    from app.bot.utils import kb

    await answer_cb(cb)
    await edit_or_send(cb, await faq_text(session, ctx.config), kb([(t("btn_back"), MenuCb(a="help"))]))


@router.message(Command("balance"))
@router.message(F.text.in_(all_labels("btn_balance")))
async def cmd_balance(message: Message, state: FSMContext, ctx: AppContext, user: User) -> None:
    await state.clear()
    text, markup = balance_view(ctx.config, user)
    await reply(message, text, markup)


@router.message(F.text.in_(all_labels("btn_profile")))
async def cmd_profile(message: Message, state: FSMContext, ctx: AppContext, session: AsyncSession, user: User) -> None:
    await state.clear()
    text, markup = await profile_view(session, ctx.config, user)
    await reply(message, text, markup)


@router.callback_query(MenuCb.filter(F.a == "profile"))
async def cb_profile(cb: CallbackQuery, ctx: AppContext, session: AsyncSession, user: User) -> None:
    await answer_cb(cb)
    text, markup = await profile_view(session, ctx.config, user)
    await edit_or_send(cb, text, markup)


@router.callback_query(MenuCb.filter(F.a == "ref"))
async def cb_referral(cb: CallbackQuery, ctx: AppContext, session: AsyncSession, user: User) -> None:
    from app.bot.utils import kb

    await answer_cb(cb)
    st = SettingsService(session, ctx.config)
    if not await st.referral_enabled():
        await edit_or_send(cb, t("referral_disabled"), kb([(t("btn_back"), MenuCb(a="profile"))]))
        return
    link = f"https://t.me/{ctx.bot_username}?start=ref_{user.tg_id}"
    text = t(
        "referral_info",
        percent=str(await st.referral_percent()),
        link=link,
        count=await UserService(session, ctx.config).referral_count(user.id),
    )
    await edit_or_send(cb, text, kb([(t("btn_back"), MenuCb(a="profile"))]))
