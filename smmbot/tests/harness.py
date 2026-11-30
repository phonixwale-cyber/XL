"""Handler-test harness: real Dispatcher + mocked Bot session (no network)."""

from __future__ import annotations

import itertools
from collections import deque
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.enums import ParseMode
from aiogram.filters.callback_data import CallbackData
from aiogram.methods import (
    AnswerCallbackQuery,
    CopyMessage,
    EditMessageReplyMarkup,
    EditMessageText,
    GetMe,
    SendDocument,
    SendMessage,
    SendPhoto,
    TelegramMethod,
)
from aiogram.types import (
    CallbackQuery,
    Chat,
    Document,
    Message,
    MessageId,
    PhotoSize,
    Update,
    User,
)

_ids = itertools.count(1)
BOT_ID = 42


class MockSession(BaseSession):
    """Records every Bot API call and returns plausible results."""

    def __init__(self) -> None:
        super().__init__()
        self.requests: list[TelegramMethod[Any]] = []
        self.errors: deque[tuple[type[TelegramMethod[Any]] | None, Exception]] = deque()
        self._message_ids = itertools.count(5000)

    def fail_next(self, exc: Exception, method: type[TelegramMethod[Any]] | None = None) -> None:
        self.errors.append((method, exc))

    async def make_request(self, bot: Bot, method: TelegramMethod[Any], timeout: int | None = None) -> Any:
        self.requests.append(method)
        if self.errors:
            kind, exc = self.errors[0]
            if kind is None or isinstance(method, kind):
                self.errors.popleft()
                raise exc
        return self._response(bot, method)

    def _message(self, bot: Bot, chat_id: Any, text: str | None) -> Message:
        chat = Chat(id=int(chat_id) if chat_id is not None else 0, type="private" if int(chat_id or 0) > 0 else "group")
        return Message(
            message_id=next(self._message_ids),
            date=datetime.now(UTC),
            chat=chat,
            from_user=User(id=BOT_ID, is_bot=True, first_name="Bot", username="testbot"),
            text=text,
        ).as_(bot)

    def _response(self, bot: Bot, method: TelegramMethod[Any]) -> Any:
        if isinstance(method, GetMe):
            return User(id=BOT_ID, is_bot=True, first_name="Bot", username="testbot")
        if isinstance(method, SendMessage | EditMessageText):
            return self._message(bot, getattr(method, "chat_id", 0), method.text)
        if isinstance(method, SendPhoto | SendDocument):
            return self._message(bot, method.chat_id, method.caption)
        if isinstance(method, EditMessageReplyMarkup):
            return self._message(bot, method.chat_id, "edited")
        if isinstance(method, CopyMessage):
            return MessageId(message_id=next(self._message_ids))
        return True

    async def close(self) -> None:
        return None

    async def stream_content(
        self,
        url: str,
        headers: dict[str, Any] | None = None,
        timeout: int = 30,
        chunk_size: int = 65536,
        raise_for_status: bool = True,
    ) -> AsyncGenerator[bytes, None]:
        yield b""


def make_bot(session: MockSession) -> Bot:
    return Bot(
        "42:TEST_TOKEN_abcdefghijklmnopqrstuvwxyz",
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )


def tg_user(user_id: int, username: str | None = None) -> User:
    return User(id=user_id, is_bot=False, first_name=f"Name{user_id}", username=username or f"user{user_id}")


def message_update(
    user_id: int,
    text: str | None = None,
    *,
    chat_id: int | None = None,
    chat_type: str = "private",
    reply_to_message_id: int | None = None,
    photo: bool = False,
    document: bool = False,
    caption: str | None = None,
    sticker: bool = False,
) -> Update:
    chat_id = chat_id if chat_id is not None else user_id
    chat = Chat(id=chat_id, type=chat_type)
    reply_to = None
    if reply_to_message_id is not None:
        reply_to = Message(
            message_id=reply_to_message_id,
            date=datetime.now(UTC),
            chat=chat,
            from_user=User(id=BOT_ID, is_bot=True, first_name="Bot"),
            text="previous",
        )
    kwargs: dict[str, Any] = {}
    if photo:
        kwargs["photo"] = [PhotoSize(file_id="photo-file-id", file_unique_id="u1", width=10, height=10)]
        kwargs["caption"] = caption
    elif document:
        kwargs["document"] = Document(file_id="doc-file-id", file_unique_id="u2", file_name="f.pdf")
        kwargs["caption"] = caption
    elif sticker:
        from aiogram.types import Sticker

        kwargs["sticker"] = Sticker(
            file_id="st", file_unique_id="st", type="regular", width=1, height=1, is_animated=False, is_video=False
        )
    else:
        kwargs["text"] = text
    msg = Message(
        message_id=next(_ids),
        date=datetime.now(UTC),
        chat=chat,
        from_user=tg_user(user_id),
        reply_to_message=reply_to,
        **kwargs,
    )
    return Update(update_id=next(_ids), message=msg)


def callback_update(
    user_id: int,
    data: CallbackData | str,
    *,
    message_text: str = "menu",
    chat_type: str = "private",
    photo_message: bool = False,
) -> Update:
    packed = data.pack() if isinstance(data, CallbackData) else data
    chat = Chat(id=user_id if chat_type == "private" else -100123, type=chat_type)
    msg_kwargs: dict[str, Any] = {}
    if photo_message:
        msg_kwargs["photo"] = [PhotoSize(file_id="p", file_unique_id="p", width=1, height=1)]
        msg_kwargs["caption"] = message_text
    else:
        msg_kwargs["text"] = message_text
    message = Message(
        message_id=next(_ids),
        date=datetime.now(UTC),
        chat=chat,
        from_user=User(id=BOT_ID, is_bot=True, first_name="Bot"),
        **msg_kwargs,
    )
    cq = CallbackQuery(id=str(next(_ids)), from_user=tg_user(user_id), chat_instance="ci", message=message, data=packed)
    return Update(update_id=next(_ids), callback_query=cq)


def texts_of(requests: list[TelegramMethod[Any]]) -> list[str]:
    out: list[str] = []
    for r in requests:
        if isinstance(r, SendMessage | EditMessageText):
            out.append(r.text)
        elif isinstance(r, SendPhoto | SendDocument):
            out.append(r.caption or "")
        elif isinstance(r, AnswerCallbackQuery):
            out.append(r.text or "")
    return out


def markup_data(requests: list[TelegramMethod[Any]]) -> list[str]:
    """All callback_data / urls of inline buttons sent in these requests."""
    out: list[str] = []
    for r in requests:
        markup = getattr(r, "reply_markup", None)
        rows = getattr(markup, "inline_keyboard", None) or []
        for row in rows:
            for b in row:
                out.append(b.callback_data or b.url or "")
    return out


class Harness:
    def __init__(self, dp: Dispatcher, bot: Bot, session: MockSession, ctx: Any) -> None:
        self.dp = dp
        self.bot = bot
        self.session = session
        self.ctx = ctx

    async def feed(self, update: Update) -> list[TelegramMethod[Any]]:
        start = len(self.session.requests)
        await self.dp.feed_update(self.bot, update, ctx=self.ctx)
        return self.session.requests[start:]

    async def send(self, user_id: int, text: str | None = None, **kwargs: Any) -> list[TelegramMethod[Any]]:
        return await self.feed(message_update(user_id, text, **kwargs))

    async def click(self, user_id: int, data: CallbackData | str, **kwargs: Any) -> list[TelegramMethod[Any]]:
        return await self.feed(callback_update(user_id, data, **kwargs))

    async def send_text(self, user_id: int, text: str, **kwargs: Any) -> str:
        return "\n".join(texts_of(await self.send(user_id, text, **kwargs)))

    async def click_text(self, user_id: int, data: CallbackData | str, **kwargs: Any) -> str:
        return "\n".join(texts_of(await self.click(user_id, data, **kwargs)))
