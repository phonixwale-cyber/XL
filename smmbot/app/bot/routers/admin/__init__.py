"""Owner/admin panel routers. Every handler is role-checked server-side by RoleMiddleware."""

from __future__ import annotations

from aiogram import Router

from app.bot.routers.admin import broadcast, menu, orders, payments, pricing, services, settings, users
from app.bot.routers.admin.common import inputs_router


def build_admin_router() -> Router:
    router = Router(name="admin")
    for sub in (menu, pricing, services, users, orders, payments, broadcast, settings):
        router.include_router(sub.router)
    router.include_router(inputs_router)
    return router
