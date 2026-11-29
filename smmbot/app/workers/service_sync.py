"""Provider service sync: on startup and every 6 hours (never automatically more than hourly)."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from app.context import AppContext
from app.services.catalog import CatalogService, SyncResult
from app.services.settings import SettingsService
from app.utils.text import esc
from app.utils.timeutil import utcnow
from app.workers.base import Worker

log = logging.getLogger(__name__)

SYNC_EVERY = timedelta(hours=6)
MIN_AUTO_GAP = timedelta(hours=1)
MANUAL_COOLDOWN = timedelta(minutes=2)


async def last_sync_time(ctx: AppContext) -> datetime | None:
    async with ctx.sessionmaker() as session:
        value = await SettingsService(session, ctx.config).get_str("last_service_sync")
    return datetime.fromisoformat(value) if value else None


async def run_service_sync(ctx: AppContext) -> SyncResult:
    services = await ctx.provider.services()
    async with ctx.sessionmaker() as session:
        result = await CatalogService(session).sync(services)
        await SettingsService(session, ctx.config).set("last_service_sync", utcnow().isoformat())
        await session.commit()
    log.info(
        "Service sync: %d total, %d new, %d removed, %d restored, %d price changes",
        result.total,
        result.created,
        result.removed,
        result.restored,
        len(result.price_changes),
    )
    if result.price_changes or result.removed:
        lines = [f"🧩 <b>Service sync</b>: {result.total} services, {result.created} new, {result.removed} removed"]
        for pid, old, new in result.price_changes[:15]:
            arrow = "🔺" if new > old else "🔻"
            lines.append(f"{arrow} provider #{pid}: ₹{esc(old)} → ₹{esc(new)} /1000")
        if len(result.price_changes) > 15:
            lines.append(f"…and {len(result.price_changes) - 15} more price changes")
        await ctx.notifier.to_log("\n".join(lines))
    return result


class ServiceSyncWorker(Worker):
    name = "service_sync"
    interval = 600.0

    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx)
        self.sync_requested = False

    def request_sync(self) -> None:
        """Ask for an early sync (e.g. after 'Incorrect service ID'); still at most hourly."""
        self.sync_requested = True
        self.wake()

    async def tick(self) -> float | None:
        if not ctx_provider_ready(self.ctx):
            return 3600.0
        last = await last_sync_time(self.ctx)
        now = utcnow()
        if self.sync_requested and (last is None or now - last >= MIN_AUTO_GAP):
            self.sync_requested = False
            await run_service_sync(self.ctx)
            return SYNC_EVERY.total_seconds()
        # Any sync (automatic or manual) resets the 6-hour clock, so automatic syncs
        # can never run more often than hourly.
        if last is not None and now - last < max(SYNC_EVERY, MIN_AUTO_GAP):
            return (SYNC_EVERY - (now - last)).total_seconds() + 5
        await run_service_sync(self.ctx)
        return SYNC_EVERY.total_seconds()


def ctx_provider_ready(ctx: AppContext) -> bool:
    return ctx.provider.configured
