"""📣 Broadcast: text or photo + optional URL button → preview → confirm → background send (resumable)."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.callbacks import AdmCb
from app.bot.routers.admin.common import ADMIN, back_kb
from app.bot.states import BroadcastFlow
from app.bot.texts import t
from app.bot.utils import answer_cb, edit_or_send, kb, reply
from app.context import AppContext
from app.db.enums import BroadcastStatus
from app.db.models import User
from app.services.audit import AuditService
from app.services.broadcast import BroadcastService
from app.utils.text import TG_CAPTION_LIMIT

log = logging.getLogger(__name__)
router = Router(name="admin_broadcast")
BACK = AdmCb(s="bc")


def broadcast_markup(button_text: str | None, button_url: str | None) -> InlineKeyboardMarkup | None:
    if button_text and button_url:
        return kb([(button_text, button_url)])
    return None


@router.callback_query(AdmCb.filter((F.s == "bc") & (F.a == "")), flags=ADMIN)
async def cb_broadcast(cb: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    await state.clear()
    await answer_cb(cb)
    service = BroadcastService(session)
    recent = await service.recent(5)
    lines = [t("adm_broadcast", recipients=await service.recipient_count())]
    rows: list[list[tuple[str, AdmCb]]] = [[(t("adm_btn_new_broadcast"), AdmCb(s="bc", a="new"))]]
    for bc in recent:
        lines.append(
            t(
                "adm_broadcast_line",
                id=bc.id,
                status=bc.status.value,
                sent=bc.sent,
                failed=bc.failed,
                blocked=bc.blocked,
                total=bc.total,
            )
        )
        if bc.status == BroadcastStatus.RUNNING:
            rows.append([(t("adm_btn_stop_broadcast", id=bc.id), AdmCb(s="bc", a="stop", id=bc.id))])
    rows.append([(t("btn_back"), AdmCb(s="m"))])
    await edit_or_send(cb, "\n".join(lines), kb(*rows))


@router.callback_query(AdmCb.filter((F.s == "bc") & (F.a == "new")), flags=ADMIN)
async def cb_new(cb: CallbackQuery, state: FSMContext) -> None:
    await answer_cb(cb)
    await state.clear()
    await state.set_state(BroadcastFlow.content)
    await edit_or_send(cb, t("adm_ask_broadcast_content"), back_kb(BACK, "btn_cancel"))


@router.message(BroadcastFlow.content, flags=ADMIN)
async def broadcast_content(message: Message, state: FSMContext) -> None:
    if message.photo:
        text = message.html_text if message.caption else None
        if text and len(text) > TG_CAPTION_LIMIT:
            await reply(message, t("adm_broadcast_caption_long"))
            return
        await state.update_data(photo=message.photo[-1].file_id, text=text)
    elif message.text:
        text = message.html_text
        if len(text) > 4000:
            await reply(message, t("adm_broadcast_text_long"))
            return
        await state.update_data(photo=None, text=text)
    else:
        await reply(message, t("adm_broadcast_bad_content"))
        return
    await state.set_state(BroadcastFlow.button)
    await reply(message, t("adm_ask_broadcast_button"), kb([(t("btn_skip"), AdmCb(s="bc", a="nobtn"))]))


async def _preview(bot_target: Message | CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    data = await state.get_data()
    chat_id = bot_target.from_user.id if bot_target.from_user else 0
    markup = broadcast_markup(data.get("button_text"), data.get("button_url"))
    try:
        if data.get("photo"):
            await ctx.bot.send_photo(chat_id, data["photo"], caption=data.get("text"), reply_markup=markup)
        else:
            await ctx.bot.send_message(chat_id, data.get("text") or "", reply_markup=markup)
    except Exception as exc:
        await state.set_state(BroadcastFlow.content)
        await ctx.bot.send_message(chat_id, t("adm_broadcast_preview_failed", error=str(exc)[:300]))
        return
    await state.set_state(BroadcastFlow.confirm)
    await ctx.bot.send_message(
        chat_id,
        t("adm_broadcast_confirm"),
        reply_markup=kb([(t("adm_btn_send_broadcast"), AdmCb(s="bc", a="go")), (t("btn_cancel"), BACK)]),
    )


@router.message(BroadcastFlow.button, F.text, flags=ADMIN)
async def broadcast_button(message: Message, state: FSMContext, ctx: AppContext) -> None:
    text, sep, url = (message.text or "").partition("|")
    text, url = text.strip(), url.strip()
    if not sep or not text or len(text) > 64 or not url.startswith(("https://", "http://", "tg://")) or len(url) > 500:
        await reply(message, t("adm_broadcast_bad_button"), kb([(t("btn_skip"), AdmCb(s="bc", a="nobtn"))]))
        return
    await state.update_data(button_text=text, button_url=url)
    await _preview(message, state, ctx)


@router.callback_query(AdmCb.filter((F.s == "bc") & (F.a == "nobtn")), BroadcastFlow.button, flags=ADMIN)
async def cb_no_button(cb: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    await answer_cb(cb)
    await state.update_data(button_text=None, button_url=None)
    await _preview(cb, state, ctx)


@router.callback_query(AdmCb.filter((F.s == "bc") & (F.a == "go")), BroadcastFlow.confirm, flags=ADMIN)
async def cb_send(cb: CallbackQuery, state: FSMContext, ctx: AppContext, session: AsyncSession, user: User) -> None:
    data = await state.get_data()
    await state.clear()
    await answer_cb(cb)
    progress = await ctx.bot.send_message(cb.from_user.id, t("adm_broadcast_started"))
    bc = await BroadcastService(session).create(
        user.id, data.get("text"), data.get("photo"), data.get("button_text"), data.get("button_url"), cb.from_user.id
    )
    bc.progress_message_id = progress.message_id
    await AuditService(session).log(user.id, "broadcast_start", f"broadcast:{bc.id}", after={"total": bc.total})
    await session.commit()
    await edit_or_send(cb, t("adm_broadcast_queued", id=bc.id, total=bc.total), back_kb(BACK))
    ctx.wake("broadcast")


@router.callback_query(AdmCb.filter((F.s == "bc") & F.a.in_({"go", "nobtn"})), flags=ADMIN)
async def cb_stale_flow(cb: CallbackQuery) -> None:
    await answer_cb(cb, t("expired_button"), alert=True)


@router.callback_query(AdmCb.filter((F.s == "bc") & (F.a == "stop")), flags=ADMIN)
async def cb_stop(cb: CallbackQuery, callback_data: AdmCb, session: AsyncSession, user: User) -> None:
    ok = await BroadcastService(session).cancel(callback_data.id)
    if ok:
        await AuditService(session).log(user.id, "broadcast_cancel", f"broadcast:{callback_data.id}")
    await session.commit()
    await answer_cb(cb, t("adm_broadcast_stopped") if ok else t("not_found"))
    await edit_or_send(cb, t("adm_broadcast_stopped") if ok else t("not_found"), back_kb(BACK))
