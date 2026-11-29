"""Shared application dependencies, injected into handlers (as ``ctx``) and workers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

import httpx
from aiogram import Bot
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.provider.client import SmmFreeClient
from app.services.fx import CryptoPriceService, FxService
from app.utils.timeutil import utcnow

if TYPE_CHECKING:
    from app.notify import Notifier
    from app.payments.base import PaymentNetwork
    from app.payments.watcher import PaymentWatcher


@dataclass
class AppContext:
    config: Settings
    sessionmaker: async_sessionmaker[AsyncSession]
    redis: Redis
    http: httpx.AsyncClient
    provider: SmmFreeClient
    fx: FxService
    prices: CryptoPriceService
    bot: Bot
    notifier: Notifier
    networks: dict[str, PaymentNetwork] = field(default_factory=dict)
    network_issues: dict[str, str] = field(default_factory=dict)
    watchers: dict[str, PaymentWatcher] = field(default_factory=dict)
    bot_username: str = ""
    wake_callbacks: dict[str, Callable[[], None]] = field(default_factory=dict)
    started_at: datetime = field(default_factory=utcnow)

    def wake(self, worker: str) -> None:
        callback = self.wake_callbacks.get(worker)
        if callback is not None:
            callback()

    def network_enabled(self, name: str) -> bool:
        return name in self.networks and name not in self.network_issues
