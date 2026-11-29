"""Dispatcher middlewares: chat gate, throttling, DB session, user upsert, bans, maintenance, roles."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.dispatcher.flags import get_flag
from aiogram.types import CallbackQuery, Message, TelegramObject, Update
from aiogram.types import User as TgUser

from app.bot.texts import t
from app.bot.utils import answer_cb
from app.context import AppContext
from app.db.enums import Role
from app.db.models import User
from app.services.settings import SettingsService
from app.services.users import UserService

log = logging.getLogger(__name__)

Handler = Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]]

THROTTLE_LIMIT = 8  # updates
THROTTLE_WINDOW = 3  # seconds


def _update_event(update: Update) -> Message | CallbackQuery | None:
    if update.message is not None:
        return update.message
    if update.callback_query is not None:
        return update.callback_query
    return None


class ChatGateMiddleware(BaseMiddleware):
    """Customers use the bot in private chats only; in groups the bot ignores messages."""

    async def __call__(self, handler: Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        assert isinstance(event, Update)
        inner = _update_event(event)
        if inner is None:
            return None  # edited messages, chat member updates, etc. are not used
        chat = inner.chat if isinstance(inner, Message) else (inner.message.chat if inner.message else None)
        if chat is not None and chat.type != "private":
            if isinstance(inner, CallbackQuery):
                await answer_cb(inner)
            return None
        if data.get("event_from_user") is None or data["event_from_user"].is_bot:
            return None
        return await handler(event, data)


class ThrottleMiddleware(BaseMiddleware):
    """Per-user rate limit stored in Redis (fails open if Redis is unavailable)."""

    def __init__(self, limit: int = THROTTLE_LIMIT, window: int = THROTTLE_WINDOW) -> None:
        self.limit = limit
        self.window = window

    async def __call__(self, handler: Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        ctx: AppContext = data["ctx"]
        tg_user: TgUser = data["event_from_user"]
        if ctx.config.is_owner(tg_user.id):
            return await handler(event, data)
        key = f"thr:{tg_user.id}"
        try:
            count = await ctx.redis.incr(key)
            if count == 1:
                await ctx.redis.expire(key, self.window)
        except Exception:
            log.warning("Throttle check skipped: Redis unavailable")
            return await handler(event, data)
        if count > self.limit:
            assert isinstance(event, Update)
            inner = _update_event(event)
            if isinstance(inner, CallbackQuery):
                await answer_cb(inner, t("too_fast"))
            elif isinstance(inner, Message) and count == self.limit + 1:
                await inner.answer(t("too_fast"))
            return None
        return await handler(event, data)


class DbSessionMiddleware(BaseMiddleware):
    """One DB session per update; committed when the handler succeeds, rolled back otherwise."""

    async def __call__(self, handler: Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        ctx: AppContext = data["ctx"]
        async with ctx.sessionmaker() as session:
            data["session"] = session
            try:
                result = await handler(event, data)
            except Exception:
                await session.rollback()
                raise
            await session.commit()
            return result


class UserMiddleware(BaseMiddleware):
    """Upsert the user, refresh last_seen and expose ``user`` / ``role`` to handlers."""

    async def __call__(self, handler: Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        ctx: AppContext = data["ctx"]
        tg_user: TgUser = data["event_from_user"]
        users = UserService(data["session"], ctx.config)
        user, created = await users.upsert(tg_user.id, tg_user.username, tg_user.first_name, tg_user.last_name, "en")
        await data["session"].commit()
        data["user"] = user
        data["role"] = user.role
        data["user_created"] = created
        data["lang"] = user.language or "en"
        return await handler(event, data)


class AccessMiddleware(BaseMiddleware):
    """Ban check and maintenance mode (staff keep access during maintenance)."""

    async def __call__(self, handler: Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        ctx: AppContext = data["ctx"]
        user: User = data["user"]
        assert isinstance(event, Update)
        inner = _update_event(event)
        if user.is_banned and user.role == Role.USER:
            reason = t("ban_reason", reason=user.ban_reason) if user.ban_reason else ""
            await self._deny(inner, t("banned").format(reason=reason))
            return None
        if user.role == Role.USER and await SettingsService(data["session"], ctx.config).maintenance():
            await self._deny(inner, t("maintenance"))
            return None
        return await handler(event, data)

    @staticmethod
    async def _deny(inner: Message | CallbackQuery | None, text: str) -> None:
        if isinstance(inner, CallbackQuery):
            await answer_cb(inner, text[:190], alert=True)
        elif isinstance(inner, Message):
            await inner.answer(text)


class RoleMiddleware(BaseMiddleware):
    """Server-side role check for every staff handler (callback data can be forged).

    Handlers declare ``flags={"role": "support" | "admin" | "owner"}``; the default is admin.
    """

    async def __call__(self, handler: Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        role: Role = data.get("role", Role.USER)
        required = Role(get_flag(data, "role") or Role.ADMIN.value)
        if not role.at_least(required):
            text = t("adm_owner_only") if required == Role.OWNER and role.at_least(Role.SUPPORT) else t("access_denied")
            if isinstance(event, CallbackQuery):
                await answer_cb(event, text, alert=True)
            elif isinstance(event, Message):
                await event.answer(text)
            return None
        return await handler(event, data)
