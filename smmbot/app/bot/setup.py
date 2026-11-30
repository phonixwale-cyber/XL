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


def build_dispatcher(storage: BaseStorage, *, throttle_limit: int | None = None) -> Dispatcher:
    """Routers are module singletons, so build exactly one dispatcher per process."""
    dp = Dispatcher(storage=storage)
    dp.update.outer_middleware(ChatGateMiddleware())
    dp.update.outer_middleware(ThrottleMiddleware(limit=throttle_limit) if throttle_limit else ThrottleMiddleware())
    dp.update.outer_middleware(DbSessionMiddleware())
    dp.update.outer_middleware(UserMiddleware())
    dp.update.outer_middleware(AccessMiddleware())

    dp.include_router(errors.router)
    # 1. every command and menu button (registered on common.router by each feature module)
    dp.include_router(common.router)
    # 2. swipe-replies to ticket messages (staff first, then customers)
    dp.include_router(support_staff.swipe_router)
    dp.include_router(support_user.swipe_router)
    # 3. staff commands/flows before customer flows, so staff commands also work from any state
    dp.include_router(_staff_router())
    # 4. customer flows and buttons
    dp.include_router(catalog.router)
    dp.include_router(order.router)
    dp.include_router(my_orders.router)
    dp.include_router(deposit.router)
    dp.include_router(support_user.router)
    # 5. hints for unexpected input; expired buttons
    dp.include_router(fallback.router)
    return dp
