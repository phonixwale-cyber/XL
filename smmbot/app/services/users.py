"""User records: upsert, lookup, roles, bans, referrals."""

from __future__ import annotations

import re
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.enums import Role
from app.db.models import Order, User
from app.utils.timeutil import utcnow

LAST_SEEN_RESOLUTION = timedelta(minutes=1)


class UserService:
    def __init__(self, session: AsyncSession, config: Settings) -> None:
        self.session = session
        self.config = config

    async def upsert(
        self,
        tg_id: int,
        username: str | None,
        first_name: str | None,
        last_name: str | None,
        language: str | None = None,
    ) -> tuple[User, bool]:
        """Create or refresh a user. Returns (user, created)."""
        now = utcnow()
        username = username[:64] if username else None
        first_name = first_name[:128] if first_name else None
        last_name = last_name[:128] if last_name else None
        role = Role.OWNER if self.config.is_owner(tg_id) else Role.USER
        stmt = (
            insert(User)
            .values(
                tg_id=tg_id,
                username=username,
                first_name=first_name,
                last_name=last_name,
                language=(language or "en")[:8],
                role=role,
                created_at=now,
                last_seen_at=now,
            )
            .on_conflict_do_nothing(index_elements=[User.tg_id])
            .returning(User.id)
        )
        new_id = (await self.session.execute(stmt)).scalar_one_or_none()
        user = (await self.session.execute(select(User).where(User.tg_id == tg_id))).scalar_one()
        created = new_id is not None
        if not created:
            changed = (
                user.username != username
                or user.first_name != first_name
                or user.last_name != last_name
                or now - user.last_seen_at > LAST_SEEN_RESOLUTION
                or user.bot_blocked
            )
            if changed:
                user.username = username
                user.first_name = first_name
                user.last_name = last_name
                user.last_seen_at = now
                user.bot_blocked = False
        if self.config.is_owner(tg_id) and user.role != Role.OWNER:
            user.role = Role.OWNER
        elif not self.config.is_owner(tg_id) and user.role == Role.OWNER:
            # removed from OWNER_IDS -> demote to admin so they keep working but lose staff mgmt
            user.role = Role.ADMIN
        await self.session.flush()
        return user, created

    async def get(self, user_id: int) -> User | None:
        return await self.session.get(User, user_id)

    async def by_tg_id(self, tg_id: int) -> User | None:
        return (await self.session.execute(select(User).where(User.tg_id == tg_id))).scalar_one_or_none()

    async def find(self, query: str) -> User | None:
        """Find by Telegram ID, internal ID (#123), @username, or order ID (o123 / order 123)."""
        q = query.strip()[:80]
        if not q:
            return None
        order_match = re.fullmatch(r"(?:order|o)\s*#?\s*(\d{1,18})", q, re.IGNORECASE)
        if order_match:
            order = await self.session.get(Order, int(order_match.group(1)))
            return await self.session.get(User, order.user_id) if order else None
        internal = re.fullmatch(r"#(\d{1,18})", q)
        if internal:
            return await self.session.get(User, int(internal.group(1)))
        if q.isdigit() and len(q) <= 18:
            num = int(q)
            user = await self.by_tg_id(num)
            if user is None:
                order = await self.session.get(Order, num)
                if order is not None:
                    return await self.session.get(User, order.user_id)
            return user
        name = q.lstrip("@")
        if not re.fullmatch(r"[A-Za-z0-9_]{1,64}", name):
            return None
        return (
            await self.session.execute(select(User).where(func.lower(User.username) == name.lower()).limit(1))
        ).scalar_one_or_none()

    async def set_referrer(self, user: User, referrer_tg_id: int) -> bool:
        """Referrer is fixed at the user's first start; no self-referral."""
        if user.referrer_id is not None or referrer_tg_id == user.tg_id:
            return False
        referrer = await self.by_tg_id(referrer_tg_id)
        if referrer is None or referrer.id == user.id:
            return False
        user.referrer_id = referrer.id
        await self.session.flush()
        return True

    async def mark_blocked(self, tg_id: int) -> None:
        await self.session.execute(update(User).where(User.tg_id == tg_id).values(bot_blocked=True))

    async def set_ban(self, user: User, banned: bool, reason: str | None) -> None:
        user.is_banned = banned
        user.ban_reason = reason[:500] if (banned and reason) else None
        await self.session.flush()

    async def set_role(self, tg_id: int, role: Role) -> User:
        user = await self.by_tg_id(tg_id)
        if user is None:
            user = User(tg_id=tg_id, role=role)
            self.session.add(user)
        else:
            user.role = role
        await self.session.flush()
        return user

    async def staff(self) -> list[User]:
        stmt = select(User).where(User.role != Role.USER).order_by(User.role, User.id)
        return list((await self.session.execute(stmt)).scalars().all())

    async def staff_tg_ids(self) -> list[int]:
        stmt = select(User.tg_id).where(User.role.in_([Role.SUPPORT, Role.ADMIN, Role.OWNER]))
        ids = set((await self.session.execute(stmt)).scalars().all())
        ids.update(self.config.owner_ids)
        return sorted(ids)

    async def referral_count(self, user_id: int) -> int:
        return int(await self.session.scalar(select(func.count(User.id)).where(User.referrer_id == user_id)) or 0)

    async def order_count(self, user_id: int) -> int:
        return int(await self.session.scalar(select(func.count(Order.id)).where(Order.user_id == user_id)) or 0)


def referral_bonus(amount: Decimal, percent: Decimal) -> Decimal:
    from app.utils.money import round_down

    if percent <= 0 or amount <= 0:
        return Decimal(0)
    return round_down(amount * percent / Decimal(100))
