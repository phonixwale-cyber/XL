"""Global error handler: log, notify LOG_CHAT_ID (throttled), reply politely. Polling never dies."""

from __future__ import annotations

import html
import logging
import traceback

from aiogram import Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import ErrorEvent

from app.bot.texts import t
from app.context import AppContext

log = logging.getLogger(__name__)
router = Router(name="errors")

ERROR_SPIKE_WINDOW = 300
ERROR_SPIKE_THRESHOLD = 20


def _ignorable(exc: BaseException) -> bool:
    if isinstance(exc, TelegramBadRequest):
        msg = exc.message.lower()
        return "query is too old" in msg or "message is not modified" in msg or "query id is invalid" in msg
    return False


@router.errors()
async def on_error(event: ErrorEvent, ctx: AppContext) -> bool:
    exc = event.exception
    if _ignorable(exc):
        return True
    update = event.update
    if isinstance(exc, TelegramForbiddenError):
        user = (
            update.message.from_user
            if update.message
            else (update.callback_query.from_user if update.callback_query else None)
        )
        if user is not None:
            await ctx.notifier.mark_blocked(user.id)
        return True
    log.error("Unhandled error in update %s", update.update_id, exc_info=exc)
    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[-3000:]
    redacted = tb
    for secret in ctx.config.secret_values():
        redacted = redacted.replace(secret, "***")
    try:
        if await ctx.redis.set("errlog:throttle", b"1", nx=True, ex=60):
            await ctx.notifier.to_log(
                f"🐞 <b>Error</b> in update {update.update_id}\n<pre>{html.escape(redacted)}</pre>"
            )
        count = await ctx.redis.incr("errlog:count")
        if count == 1:
            await ctx.redis.expire("errlog:count", ERROR_SPIKE_WINDOW)
        if count == ERROR_SPIKE_THRESHOLD:
            await ctx.notifier.to_owners(
                f"🚨 <b>Error spike</b>: {count} errors in the last {ERROR_SPIKE_WINDOW // 60} minutes. "
                "Check the logs.",
                key="error_spike",
                cooldown=3600,
            )
    except Exception:
        log.exception("Could not report error")
    try:
        if update.callback_query is not None:
            await update.callback_query.answer(t("error_generic")[:190], show_alert=True)
        elif update.message is not None:
            await update.message.answer(t("error_generic"))
    except Exception:
        log.debug("Could not send error reply")
    return True
