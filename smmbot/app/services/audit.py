from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AdminAuditLog


def _jsonable(value: Any) -> Any:
    if value is None:
        return None
    return json.loads(json.dumps(value, default=lambda o: str(o) if isinstance(o, Decimal) else repr(o)))


class AuditService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def log(
        self,
        actor_id: int | None,
        action: str,
        target: str | None = None,
        before: Any = None,
        after: Any = None,
    ) -> AdminAuditLog:
        entry = AdminAuditLog(
            actor_id=actor_id,
            action=action[:64],
            target=target[:128] if target else None,
            before=_jsonable(before),
            after=_jsonable(after),
        )
        self.session.add(entry)
        await self.session.flush()
        return entry

    async def recent(self, offset: int = 0, limit: int = 10) -> tuple[list[AdminAuditLog], int]:
        total = int(await self.session.scalar(select(func.count(AdminAuditLog.id))) or 0)
        rows = (
            await self.session.execute(
                select(AdminAuditLog).order_by(AdminAuditLog.id.desc()).offset(offset).limit(limit)
            )
        ).scalars()
        return list(rows), total
