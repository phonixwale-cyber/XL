"""USD/INR auto-update every 6 hours; alerts the owner when the rate is older than 48 hours."""

from __future__ import annotations

import logging
from datetime import timedelta

from app.services.fx import FxUnavailableError
from app.services.settings import SettingsService
from app.utils.timeutil import utcnow
from app.workers.base import Worker

log = logging.getLogger(__name__)

UPDATE_EVERY = timedelta(hours=6)
RETRY_AFTER_FAILURE = timedelta(minutes=30)


class FxUpdaterWorker(Worker):
    name = "fx_updater"
    interval = UPDATE_EVERY.total_seconds()

    async def tick(self) -> float | None:
        ctx = self.ctx
        async with ctx.sessionmaker() as session:
            snap = await SettingsService(session, ctx.config).fx_snapshot()
            if snap is not None and utcnow() - snap.updated_at < UPDATE_EVERY:
                return (UPDATE_EVERY - (utcnow() - snap.updated_at)).total_seconds() + 5
            try:
                await ctx.fx.update(session)
                await session.commit()
            except FxUnavailableError as exc:
                await session.rollback()
                log.warning("FX update failed: %s", exc)
                if await ctx.fx.is_stale(session):
                    await ctx.notifier.to_owners(
                        "⚠️ <b>Exchange rate problem</b>\nUSD/INR could not be updated and the stored rate is "
                        "missing or older than 48 hours. Set a manual rate in /admin → 💹 Pricing.",
                        key="fx_stale",
                        cooldown=6 * 3600,
                    )
                return RETRY_AFTER_FAILURE.total_seconds()
        return UPDATE_EVERY.total_seconds()
