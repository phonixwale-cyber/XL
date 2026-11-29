"""Telegram helpers: safe callback answers, edit-or-send, pagination, keyboards."""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Sequence
from typing import TypeVar

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters.callback_data import CallbackData
from aiogram.types import (
    CallbackQuery,
    InaccessibleMessage,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

from app.bot.texts import t
from app.utils.text import split_message

log = logging.getLogger(__name__)

PAGE_SIZE = 8
T = TypeVar("T")

Button = tuple[str, CallbackData | str]


def btn(text: str, data: CallbackData | str) -> InlineKeyboardButton:
    if isinstance(data, CallbackData):
        return InlineKeyboardButton(text=text, callback_data=data.pack())
    if data.startswith(("http://", "https://", "tg://")):
        return InlineKeyboardButton(text=text, url=data)
    return InlineKeyboardButton(text=text, callback_data=data)


def kb(*rows: Sequence[Button]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[btn(text, data) for text, data in row] for row in rows if row])


def kb_rows(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[r for r in rows if r])


def main_menu_kb(lang: str = "en") -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text=t("btn_new_order", lang)), KeyboardButton(text=t("btn_add_funds", lang))],
        [KeyboardButton(text=t("btn_balance", lang)), KeyboardButton(text=t("btn_orders", lang))],
        [KeyboardButton(text=t("btn_support", lang)), KeyboardButton(text=t("btn_profile", lang))],
        [KeyboardButton(text=t("btn_help", lang))],
    ]
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True, is_persistent=True)


def paginate[T](items: Sequence[T], page: int, per_page: int = PAGE_SIZE) -> tuple[list[T], int, int]:
    pages = max(1, math.ceil(len(items) / per_page))
    page = min(max(page, 0), pages - 1)
    start = page * per_page
    return list(items[start : start + per_page]), page, pages


def pages_count(total: int, per_page: int = PAGE_SIZE) -> int:
    return max(1, math.ceil(total / per_page))


def nav_row(page: int, pages: int, make: Callable[[int], CallbackData]) -> list[InlineKeyboardButton]:
    if pages <= 1:
        return []
    row: list[InlineKeyboardButton] = []
    if page > 0:
        row.append(btn(t("btn_prev"), make(page - 1)))
    row.append(btn(t("page_indicator", page=page + 1, pages=pages), make(page)))
    if page < pages - 1:
        row.append(btn(t("btn_next"), make(page + 1)))
    return row


async def answer_cb(cb: CallbackQuery, text: str | None = None, *, alert: bool = False) -> None:
    """Always answer callback queries; ignore 'query is too old' and similar."""
    try:
        await cb.answer(text, show_alert=alert)
    except TelegramBadRequest as exc:
        log.debug("callback answer ignored: %s", exc.message)


def _not_modified(exc: TelegramBadRequest) -> bool:
    return "message is not modified" in exc.message.lower()


async def edit_or_send(
    event: CallbackQuery | Message,
    text: str,
    markup: InlineKeyboardMarkup | None = None,
) -> Message | None:
    """Edit the callback's message if possible; otherwise send a new one."""
    if isinstance(event, CallbackQuery):
        msg = event.message
        if isinstance(msg, Message) and msg.text is not None and len(text) <= 4096:
            try:
                result = await msg.edit_text(text, reply_markup=markup, disable_web_page_preview=True)
                return result if isinstance(result, Message) else msg
            except TelegramBadRequest as exc:
                if _not_modified(exc):
                    return msg
                log.debug("edit failed, sending new message: %s", exc.message)
        chat_id = msg.chat.id if msg is not None else event.from_user.id
        bot = event.bot
        if bot is None:
            return None
        return await send_text(bot, chat_id, text, markup)
    if event.bot is None:
        return None
    return await send_text(event.bot, event.chat.id, text, markup)


async def send_text(bot: object, chat_id: int, text: str, markup: object = None) -> Message | None:
    from aiogram import Bot

    assert isinstance(bot, Bot)
    sent: Message | None = None
    chunks = split_message(text)
    for i, chunk in enumerate(chunks):
        try:
            sent = await bot.send_message(
                chat_id,
                chunk,
                reply_markup=markup if i == len(chunks) - 1 else None,  # type: ignore[arg-type]
                disable_web_page_preview=True,
            )
        except TelegramForbiddenError:
            return None
    return sent


async def reply(
    message: Message, text: str, markup: InlineKeyboardMarkup | ReplyKeyboardMarkup | None = None
) -> Message | None:
    if message.bot is None:
        return None
    return await send_text(message.bot, message.chat.id, text, markup)


async def remove_markup(cb: CallbackQuery) -> None:
    msg = cb.message
    if isinstance(msg, Message):
        try:
            await msg.edit_reply_markup(reply_markup=None)
        except TelegramBadRequest as exc:
            log.debug("could not remove markup: %s", exc.message)


def message_of(cb: CallbackQuery) -> Message | None:
    msg = cb.message
    if msg is None or isinstance(msg, InaccessibleMessage):
        return None
    return msg
