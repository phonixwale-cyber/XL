"""Ticket auto-close, daily report (09:00 local), heartbeat file, broadcast sender."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import datetime, timedelta
from pathlib import Path

from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardMarkup

from app.bot.texts import t
from app.bot.utils import kb
from app.db.enums import BroadcastStatus
from app.db.models import Broadcast, User
from app.services.broadcast import BroadcastService
from app.services.settings import SettingsService
from app.services.stats import StatsService
from app.services.support import SupportService
from app.services.users import UserService
from app.utils.money import fmt_money
from app.utils.timeutil import utcnow
from app.workers.base import Worker

log = logging.getLogger(__name__)

REPORT_HOUR = 9


class TicketAutoCloseWorker(Worker):
    name = "ticket_autoclose"
    interval = 1800.0

    async def tick(self) -> float | None:
        ctx = self.ctx
        notices: list[tuple[int, int]] = []
        async with ctx.sessionmaker() as session:
            hours = await SettingsService(session, ctx.config).ticket_autoclose_hours()
            service = SupportService(session)
            for ticket in await service.autoclose_candidates(hours):
                if await service.close(ticket, None, "auto"):
                    owner = await session.get(User, ticket.user_id)
                    if owner is not None:
                        notices.append((owner.tg_id, ticket.id))
            await session.commit()
        for tg_id, ticket_id in notices:
            await ctx.notifier.to_user(tg_id, t("ticket_autoclosed", id=ticket_id))
        return None


def seconds_until(hour: int, now_local: datetime) -> float:
    target = now_local.replace(hour=hour, minute=0, second=0, microsecond=0)
    if target <= now_local:
        target += timedelta(days=1)
    return (target - now_local).total_seconds()


class DailyReportWorker(Worker):
    name = "daily_report"
    interval = 3600.0

    async def tick(self) -> float | None:
        ctx = self.ctx
        now_local = utcnow().astimezone(ctx.config.tz)
        today = now_local.date().isoformat()
        async with ctx.sessionmaker() as session:
            st = SettingsService(session, ctx.config)
            last = await st.get_str("daily_report_last")
            if now_local.hour >= REPORT_HOUR and last != today:
                text = await self.build_report(session)
                await st.set("daily_report_last", today)
                await session.commit()
                await ctx.notifier.to_owners(text)
        return min(seconds_until(REPORT_HOUR, now_local) + 5, 6 * 3600)

    async def build_report(self, session: object) -> str:
        from sqlalchemy.ext.asyncio import AsyncSession

        assert isinstance(session, AsyncSession)
        ctx = self.ctx
        day = await StatsService(session, ctx.config.tz).day(-1)
        cur = ctx.config.shop_currency
        return t(
            "daily_report",
            new_users=day.new_users,
            orders=day.orders,
            deposits=fmt_money(day.deposits, cur),
            sales=fmt_money(day.sales, cur),
            cost=fmt_money(day.cost, cur),
            profit=fmt_money(day.profit, cur),
        )


class HeartbeatWorker(Worker):
    name = "heartbeat"
    interval = 30.0

    def _write(self) -> None:
        directory = Path(self.ctx.config.data_dir)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "heartbeat").write_text(utcnow().isoformat())

    async def tick(self) -> float | None:
        await asyncio.to_thread(self._write)
        return None


class BroadcastWorker(Worker):
    """Sends running broadcasts at a safe rate; progress and cursor are persisted (resumes after restart)."""

    name = "broadcast"
    interval = 15.0
    batch = 25
    per_message_delay = 0.05  # ~20 messages/second, below Telegram's ~30/s global limit

    async def tick(self) -> float | None:
        ctx = self.ctx
        async with ctx.sessionmaker() as session:
            bc = await BroadcastService(session).next_running()
            if bc is None:
                return None
            recipients = await BroadcastService(session).recipients(bc.cursor, self.batch)
            snapshot = (bc.id, bc.text, bc.photo_file_id, bc.button_text, bc.button_url)
        if not recipients:
            await self._finish(snapshot[0])
            return 1.0
        bc_id, text, photo, button_text, button_url = snapshot
        markup = kb([(button_text, button_url)]) if button_text and button_url else None
        sent = failed = blocked = 0
        last_user = 0
        for user_id, tg_id in recipients:
            result = await self._send_one(tg_id, text, photo, markup)
            if result == "sent":
                sent += 1
            elif result == "blocked":
                blocked += 1
                async with ctx.sessionmaker() as session:
                    await UserService(session, ctx.config).mark_blocked(tg_id)
                    await session.commit()
            else:
                failed += 1
            last_user = user_id
            await asyncio.sleep(self.per_message_delay)
        async with ctx.sessionmaker() as session:
            row = await session.get(Broadcast, bc_id)
            if row is None:
                return None
            row.sent += sent
            row.failed += failed
            row.blocked += blocked
            row.cursor = max(row.cursor, last_user)
            canceled = row.status != BroadcastStatus.RUNNING
            progress = (row.progress_chat_id, row.progress_message_id, row.sent, row.failed, row.blocked, row.total)
            await session.commit()
        await self._progress(*progress)
        return None if canceled else 0.1

    async def _send_one(
        self, tg_id: int, text: str | None, photo: str | None, markup: InlineKeyboardMarkup | None
    ) -> str:
        for _ in range(3):
            try:
                if photo:
                    await self.ctx.bot.send_photo(tg_id, photo, caption=text, reply_markup=markup)
                else:
                    await self.ctx.bot.send_message(tg_id, text or "", reply_markup=markup)
                return "sent"
            except TelegramRetryAfter as exc:
                await asyncio.sleep(exc.retry_after + 1)
            except TelegramForbiddenError:
                return "blocked"
            except TelegramAPIError as exc:
                log.info("Broadcast to %s failed: %s", tg_id, exc)
                return "failed"
        return "failed"

    async def _progress(
        self, chat_id: int | None, message_id: int | None, sent: int, failed: int, blocked: int, total: int
    ) -> None:
        if not chat_id or not message_id:
            return
        with contextlib.suppress(TelegramAPIError):
            await self.ctx.bot.edit_message_text(
                t("adm_broadcast_progress", sent=sent, failed=failed, blocked=blocked, total=total),
                chat_id=chat_id,
                message_id=message_id,
            )

    async def _finish(self, bc_id: int) -> None:
        ctx = self.ctx
        async with ctx.sessionmaker() as session:
            row = await session.get(Broadcast, bc_id)
            if row is None or row.status != BroadcastStatus.RUNNING:
                return
            row.status = BroadcastStatus.DONE
            row.finished_at = utcnow()
            chat_id = row.progress_chat_id
            text = t(
                "adm_broadcast_done", id=row.id, sent=row.sent, failed=row.failed, blocked=row.blocked, total=row.total
            )
            await session.commit()
        if chat_id:
            await ctx.notifier.to_user(chat_id, text)
