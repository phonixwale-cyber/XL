"""Outbound Telegram messages for workers and handlers, with Telegram's limits respected."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from typing import Any

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
)
from aiogram.types import BufferedInputFile, InlineKeyboardMarkup, Message
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.services.settings import SettingsService
from app.services.users import UserService
from app.utils.text import TG_CAPTION_LIMIT, split_message, truncate

log = logging.getLogger(__name__)

GROUP_LIMIT_PER_MINUTE = 20


class RateLimiter:
    """Sliding-window limiter: at most ``limit`` calls per ``window`` seconds per key."""

    def __init__(self, limit: int, window: float = 60.0) -> None:
        self.limit = limit
        self.window = window
        self._events: dict[int, deque[float]] = {}
        self._lock = asyncio.Lock()

    async def acquire(self, key: int) -> None:
        while True:
            async with self._lock:
                now = time.monotonic()
                events = self._events.setdefault(key, deque())
                while events and now - events[0] >= self.window:
                    events.popleft()
                if len(events) < self.limit:
                    events.append(now)
                    return
                wait = self.window - (now - events[0]) + 0.05
            await asyncio.sleep(wait)


class Notifier:
    def __init__(
        self,
        bot: Bot,
        config: Settings,
        sessionmaker: async_sessionmaker[AsyncSession],
        redis: Redis,
        *,
        group_limit: int = GROUP_LIMIT_PER_MINUTE,
    ) -> None:
        self.bot = bot
        self.config = config
        self.sessionmaker = sessionmaker
        self.redis = redis
        self.group_limiter = RateLimiter(group_limit)

    async def send(
        self,
        chat_id: int,
        text: str,
        *,
        reply_markup: InlineKeyboardMarkup | None = None,
        photo: bytes | str | None = None,
        document: tuple[str, bytes] | None = None,
        retries: int = 3,
    ) -> Message | None:
        """Send text (split if long), a photo or a document. Never raises."""
        if chat_id < 0:
            await self.group_limiter.acquire(chat_id)
        for attempt in range(retries):
            try:
                if photo is not None:
                    file = BufferedInputFile(photo, "qr.png") if isinstance(photo, bytes) else photo
                    return await self.bot.send_photo(
                        chat_id, file, caption=truncate(text, TG_CAPTION_LIMIT), reply_markup=reply_markup
                    )
                if document is not None:
                    name, data = document
                    return await self.bot.send_document(
                        chat_id,
                        BufferedInputFile(data, name),
                        caption=truncate(text, TG_CAPTION_LIMIT),
                        reply_markup=reply_markup,
                    )
                chunks = split_message(text)
                sent: Message | None = None
                for i, chunk in enumerate(chunks):
                    sent = await self.bot.send_message(
                        chat_id,
                        chunk,
                        reply_markup=reply_markup if i == len(chunks) - 1 else None,
                        disable_web_page_preview=True,
                    )
                return sent
            except TelegramRetryAfter as exc:
                log.warning("Flood control for chat %s: sleeping %ss", chat_id, exc.retry_after)
                await asyncio.sleep(exc.retry_after + 0.5)
            except TelegramForbiddenError:
                if chat_id > 0:
                    await self.mark_blocked(chat_id)
                return None
            except TelegramBadRequest as exc:
                log.warning("Bad request sending to %s: %s", chat_id, exc.message)
                return None
            except TelegramNetworkError as exc:
                log.warning("Network error sending to %s (attempt %d): %s", chat_id, attempt + 1, exc)
                await asyncio.sleep(1 + attempt)
            except TelegramAPIError as exc:
                log.warning("Telegram error sending to %s: %s", chat_id, exc)
                return None
        return None

    async def mark_blocked(self, tg_id: int) -> None:
        try:
            async with self.sessionmaker() as session:
                await UserService(session, self.config).mark_blocked(tg_id)
                await session.commit()
        except Exception:
            log.exception("Could not mark user %s as blocked", tg_id)

    async def to_user(self, tg_id: int, text: str, **kwargs: Any) -> Message | None:
        return await self.send(tg_id, text, **kwargs)

    async def to_staff(self, text: str, **kwargs: Any) -> Message | None:
        chat = self.config.staff_chat_id or self.config.log_chat_id
        if chat is None:
            return None
        return await self.send(chat, text, **kwargs)

    async def to_log(self, text: str, *, kind: str | None = None, **kwargs: Any) -> Message | None:
        if kind is not None:
            try:
                async with self.sessionmaker() as session:
                    if not await SettingsService(session, self.config).notify_enabled(kind):
                        return None
            except Exception:
                log.exception("Could not read notification settings")
        chat = self.config.log_chat_id or self.config.staff_chat_id
        if chat is None:
            return None
        return await self.send(chat, text, **kwargs)

    async def to_owners(self, text: str, *, key: str | None = None, cooldown: int = 3600, **kwargs: Any) -> int:
        """Alert every owner. With ``key``, the same alert is sent at most once per ``cooldown`` seconds."""
        if key is not None:
            try:
                fresh = await self.redis.set(f"alert:{key}", b"1", nx=True, ex=cooldown)
            except Exception:
                fresh = True
            if not fresh:
                return 0
        sent = 0
        for owner in self.config.owner_ids:
            if await self.send(owner, text, **kwargs) is not None:
                sent += 1
        return sent

    async def to_staff_members(self, text: str, **kwargs: Any) -> int:
        async with self.sessionmaker() as session:
            ids = await UserService(session, self.config).staff_tg_ids()
        sent = 0
        for tg_id in ids:
            if await self.send(tg_id, text, **kwargs) is not None:
                sent += 1
        return sent
