"""Base class for background workers: a resilient loop that never crashes the bot."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from abc import ABC, abstractmethod

from app.context import AppContext

log = logging.getLogger(__name__)


class Worker(ABC):
    name = "worker"
    interval: float = 60.0

    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self._stop = asyncio.Event()
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.consecutive_failures = 0

    @abstractmethod
    async def tick(self) -> float | None:
        """One unit of work. Return a custom delay (seconds) or None for the default interval."""

    async def on_start(self) -> None:
        return None

    def wake(self) -> None:
        self._wake.set()

    async def run(self) -> None:
        try:
            await self.on_start()
        except Exception:
            log.exception("%s: start-up step failed", self.name)
        while not self._stop.is_set():
            delay: float | None = None
            try:
                delay = await self.tick()
                self.consecutive_failures = 0
            except asyncio.CancelledError:
                raise
            except Exception:
                self.consecutive_failures += 1
                log.exception("%s: tick failed (%d in a row)", self.name, self.consecutive_failures)
                delay = min(self.interval * (2 ** min(self.consecutive_failures, 5)), 900)
            await self._sleep(self.interval if delay is None else delay)

    async def _sleep(self, seconds: float) -> None:
        self._wake.clear()
        stop = asyncio.ensure_future(self._stop.wait())
        wake = asyncio.ensure_future(self._wake.wait())
        try:
            await asyncio.wait({stop, wake}, timeout=max(seconds, 0.0), return_when=asyncio.FIRST_COMPLETED)
        finally:
            for fut in (stop, wake):
                fut.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await fut

    def start(self) -> asyncio.Task[None]:
        self._task = asyncio.create_task(self.run(), name=self.name)
        return self._task

    async def stop(self, grace: float = 10.0) -> None:
        self._stop.set()
        if self._task is None:
            return
        try:
            await asyncio.wait_for(asyncio.shield(self._task), timeout=grace)
        except (TimeoutError, asyncio.CancelledError):
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
