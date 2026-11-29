"""Dispatcher assembly: middlewares and routers in the right order."""

from __future__ import annotations

from aiogram import Dispatcher, Router
from aiogram.fsm.storage.base import BaseStorage

from app.bot import errors
from app.bot.middlewares import (
    AccessMiddleware,
    ChatGateMiddleware,
    DbSessionMiddleware,
    RoleMiddleware,
    ThrottleMiddleware,
    UserMiddleware,
)
from app.bot.routers import catalog, common, deposit, fallback, my_orders, order, support_staff, support_user
from app.bot.routers.admin import build_admin_router


def _staff_router() -> Router:
    router = Router(name="staff")
    router.message.middleware(RoleMiddleware())
    router.callback_query.middleware(RoleMiddleware())
    router.include_router(support_staff.router)
    router.include_router(build_admin_router())
    return router


def build_dispatcher(storage: BaseStorage) -> Dispatcher:
    """Routers are module singletons, so build exactly one dispatcher per process."""
    dp = Dispatcher(storage=storage)
    dp.update.outer_middleware(ChatGateMiddleware())
    dp.update.outer_middleware(ThrottleMiddleware())
    dp.update.outer_middleware(DbSessionMiddleware())
    dp.update.outer_middleware(UserMiddleware())
    dp.update.outer_middleware(AccessMiddleware())

    dp.include_router(errors.router)
    dp.include_router(common.router)  # commands & menu buttons work from ANY state
    dp.include_router(support_staff.swipe_router)  # staff swipe-replies to ticket messages
    dp.include_router(support_user.swipe_router)  # users swipe-reply to support messages
    dp.include_router(catalog.router)
    dp.include_router(order.router)
    dp.include_router(my_orders.router)
    dp.include_router(deposit.router)
    dp.include_router(support_user.router)
    dp.include_router(_staff_router())
    dp.include_router(fallback.router)
    return dp
