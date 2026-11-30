"""Support desk: tickets, messages, assignment, queues, auto-close, quick replies, message refs."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.enums import TicketCategory, TicketStatus
from app.db.models import MessageRef, QuickReply, Ticket, TicketMessage, User
from app.utils.timeutil import utcnow

MAX_OPEN_TICKETS = 3
MAX_MESSAGE_LEN = 3000
QUEUES = ("unassigned", "mine", "open", "closed")


class TicketLimitError(Exception):
    pass


class TicketClosedError(Exception):
    pass


class SupportService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def open_count(self, user_id: int) -> int:
        return int(
            await self.session.scalar(
                select(func.count(Ticket.id)).where(Ticket.user_id == user_id, Ticket.status == TicketStatus.OPEN)
            )
            or 0
        )

    async def create_ticket(
        self,
        user: User,
        category: TicketCategory,
        *,
        text: str | None,
        media_type: str | None = None,
        file_id: str | None = None,
        order_id: int | None = None,
        invoice_id: int | None = None,
        tx_hash: str | None = None,
    ) -> Ticket:
        if await self.open_count(user.id) >= MAX_OPEN_TICKETS:
            raise TicketLimitError()
        now = utcnow()
        ticket = Ticket(
            user_id=user.id,
            category=category,
            status=TicketStatus.OPEN,
            order_id=order_id,
            invoice_id=invoice_id,
            tx_hash=tx_hash[:128] if tx_hash else None,
            awaiting="staff",
            created_at=now,
            last_activity_at=now,
        )
        self.session.add(ticket)
        await self.session.flush()
        await self.add_message(ticket, user.id, is_staff=False, text=text, media_type=media_type, file_id=file_id)
        return ticket

    async def add_message(
        self,
        ticket: Ticket,
        author_id: int | None,
        *,
        is_staff: bool,
        text: str | None,
        internal: bool = False,
        media_type: str | None = None,
        file_id: str | None = None,
    ) -> TicketMessage:
        if ticket.status == TicketStatus.CLOSED and not is_staff:
            raise TicketClosedError()
        msg = TicketMessage(
            ticket_id=ticket.id,
            author_id=author_id,
            is_staff=is_staff,
            is_internal_note=internal,
            text=text[:MAX_MESSAGE_LEN] if text else None,
            media_type=media_type,
            file_id=file_id,
        )
        self.session.add(msg)
        if not internal:
            ticket.last_activity_at = utcnow()
            ticket.awaiting = "user" if is_staff else "staff"
        await self.session.flush()
        return msg

    async def get(self, ticket_id: int) -> Ticket | None:
        return await self.session.get(Ticket, ticket_id)

    async def get_for_user(self, user_id: int, ticket_id: int) -> Ticket | None:
        ticket = await self.session.get(Ticket, ticket_id)
        if ticket is None or ticket.user_id != user_id:
            return None
        return ticket

    async def list_for_user(self, user_id: int, offset: int, limit: int) -> tuple[list[Ticket], int]:
        total = int(await self.session.scalar(select(func.count(Ticket.id)).where(Ticket.user_id == user_id)) or 0)
        rows = await self.session.execute(
            select(Ticket)
            .where(Ticket.user_id == user_id)
            .order_by(Ticket.status, Ticket.last_activity_at.desc())
            .offset(offset)
            .limit(limit)
        )
        return list(rows.scalars().all()), total

    async def messages(self, ticket_id: int, *, include_internal: bool) -> list[TicketMessage]:
        stmt = select(TicketMessage).where(TicketMessage.ticket_id == ticket_id)
        if not include_internal:
            stmt = stmt.where(TicketMessage.is_internal_note.is_(False))
        return list((await self.session.execute(stmt.order_by(TicketMessage.id))).scalars().all())

    async def assign(self, ticket: Ticket, staff_id: int) -> None:
        ticket.assigned_to_id = staff_id
        await self.session.flush()

    async def close(self, ticket: Ticket, by_id: int | None, reason: str) -> bool:
        if ticket.status == TicketStatus.CLOSED:
            return False
        ticket.status = TicketStatus.CLOSED
        ticket.closed_at = utcnow()
        ticket.closed_by_id = by_id
        ticket.close_reason = reason[:32]
        await self.session.flush()
        return True

    async def reopen(self, ticket: Ticket) -> bool:
        if ticket.status == TicketStatus.OPEN:
            return False
        ticket.status = TicketStatus.OPEN
        ticket.closed_at = None
        ticket.closed_by_id = None
        ticket.close_reason = None
        ticket.last_activity_at = utcnow()
        await self.session.flush()
        return True

    async def queue(self, name: str, staff_id: int, offset: int, limit: int) -> tuple[list[Ticket], int]:
        cond: list[object]
        if name == "unassigned":
            cond = [Ticket.status == TicketStatus.OPEN, Ticket.assigned_to_id.is_(None)]
        elif name == "mine":
            cond = [Ticket.status == TicketStatus.OPEN, Ticket.assigned_to_id == staff_id]
        elif name == "closed":
            cond = [Ticket.status == TicketStatus.CLOSED]
        else:
            cond = [Ticket.status == TicketStatus.OPEN]
        total = int(await self.session.scalar(select(func.count(Ticket.id)).where(*cond)) or 0)  # type: ignore[arg-type]
        order = Ticket.closed_at.desc() if name == "closed" else Ticket.last_activity_at.asc()
        rows = await self.session.execute(
            select(Ticket).where(*cond).order_by(order).offset(offset).limit(limit)  # type: ignore[arg-type]
        )
        return list(rows.scalars().all()), total

    async def autoclose_candidates(self, hours: int, now: datetime | None = None) -> list[Ticket]:
        cutoff = (now or utcnow()) - timedelta(hours=hours)
        rows = await self.session.execute(
            select(Ticket).where(
                Ticket.status == TicketStatus.OPEN,
                Ticket.awaiting == "user",
                Ticket.last_activity_at < cutoff,
            )
        )
        return list(rows.scalars().all())

    async def open_total(self) -> int:
        return int(
            await self.session.scalar(select(func.count(Ticket.id)).where(Ticket.status == TicketStatus.OPEN)) or 0
        )

    # ---- swipe-reply references
    async def add_ref(self, chat_id: int, message_id: int, ticket_id: int) -> None:
        stmt = insert(MessageRef).values(chat_id=chat_id, message_id=message_id, ticket_id=ticket_id)
        await self.session.execute(stmt.on_conflict_do_nothing(constraint="uq_message_refs_chat_message"))

    async def ticket_for_ref(self, chat_id: int, message_id: int) -> int | None:
        return await self.session.scalar(
            select(MessageRef.ticket_id).where(MessageRef.chat_id == chat_id, MessageRef.message_id == message_id)
        )

    # ---- quick replies
    async def quick_replies(self) -> list[QuickReply]:
        return list((await self.session.execute(select(QuickReply).order_by(QuickReply.id))).scalars().all())

    async def add_quick_reply(self, title: str, text: str) -> QuickReply:
        qr = QuickReply(title=title[:64], text=text[:MAX_MESSAGE_LEN])
        self.session.add(qr)
        await self.session.flush()
        return qr

    async def delete_quick_reply(self, qr_id: int) -> bool:
        qr = await self.session.get(QuickReply, qr_id)
        if qr is None:
            return False
        await self.session.delete(qr)
        await self.session.flush()
        return True
