"""Broadcast records: creation, recipients paging (resumable cursor), counters."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.enums import BroadcastStatus
from app.db.models import Broadcast, User
from app.utils.timeutil import utcnow


def _recipient_filter() -> list[object]:
    return [User.is_banned.is_(False), User.bot_blocked.is_(False)]


class BroadcastService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def recipient_count(self) -> int:
        return int(await self.session.scalar(select(func.count(User.id)).where(*_recipient_filter())) or 0)  # type: ignore[arg-type]

    async def create(
        self,
        actor_id: int,
        text: str | None,
        photo_file_id: str | None,
        button_text: str | None,
        button_url: str | None,
        progress_chat_id: int | None,
    ) -> Broadcast:
        bc = Broadcast(
            created_by_id=actor_id,
            text=text,
            photo_file_id=photo_file_id,
            button_text=button_text,
            button_url=button_url,
            status=BroadcastStatus.RUNNING,
            total=await self.recipient_count(),
            progress_chat_id=progress_chat_id,
        )
        self.session.add(bc)
        await self.session.flush()
        return bc

    async def next_running(self) -> Broadcast | None:
        stmt = select(Broadcast).where(Broadcast.status == BroadcastStatus.RUNNING).order_by(Broadcast.id).limit(1)
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def recipients(self, after_user_id: int, limit: int) -> list[tuple[int, int]]:
        stmt = (
            select(User.id, User.tg_id)
            .where(User.id > after_user_id, *_recipient_filter())  # type: ignore[arg-type]
            .order_by(User.id)
            .limit(limit)
        )
        return [(int(r[0]), int(r[1])) for r in (await self.session.execute(stmt)).all()]

    async def cancel(self, broadcast_id: int) -> bool:
        bc = await self.session.get(Broadcast, broadcast_id)
        if bc is None or bc.status != BroadcastStatus.RUNNING:
            return False
        bc.status = BroadcastStatus.CANCELED
        bc.finished_at = utcnow()
        await self.session.flush()
        return True

    async def recent(self, limit: int = 5) -> list[Broadcast]:
        stmt = select(Broadcast).order_by(Broadcast.id.desc()).limit(limit)
        return list((await self.session.execute(stmt)).scalars().all())
