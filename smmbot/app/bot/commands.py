"""Bot command menus: public commands for everyone, plus /admin and /audit for staff (chat scope)."""

from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BotCommand, BotCommandScopeChat, BotCommandScopeDefault

from app.db.enums import Role

log = logging.getLogger(__name__)

USER_COMMANDS = [
    BotCommand(command="start", description="Start / main menu"),
    BotCommand(command="new", description="New order"),
    BotCommand(command="services", description="Browse services"),
    BotCommand(command="balance", description="Your balance"),
    BotCommand(command="deposit", description="Add funds"),
    BotCommand(command="orders", description="Your orders"),
    BotCommand(command="order", description="Order details: /order <id>"),
    BotCommand(command="support", description="Contact support"),
    BotCommand(command="help", description="Help"),
    BotCommand(command="menu", description="Main menu"),
    BotCommand(command="cancel", description="Cancel the current action"),
]
STAFF_COMMANDS = [
    *USER_COMMANDS,
    BotCommand(command="admin", description="Admin panel"),
    BotCommand(command="tickets", description="Support queues"),
]
ADMIN_COMMANDS = [*STAFF_COMMANDS, BotCommand(command="audit", description="Check balances against the ledger")]


async def set_default_commands(bot: Bot) -> None:
    await bot.set_my_commands(USER_COMMANDS, scope=BotCommandScopeDefault())


async def set_staff_commands(bot: Bot, tg_id: int, role: Role) -> None:
    try:
        if role == Role.USER:
            await bot.delete_my_commands(scope=BotCommandScopeChat(chat_id=tg_id))
        elif role == Role.SUPPORT:
            await bot.set_my_commands(STAFF_COMMANDS, scope=BotCommandScopeChat(chat_id=tg_id))
        else:
            await bot.set_my_commands(ADMIN_COMMANDS, scope=BotCommandScopeChat(chat_id=tg_id))
    except TelegramAPIError as exc:
        # Happens if the staff member never started the bot; harmless.
        log.info("Could not set commands for %s: %s", tg_id, exc)
