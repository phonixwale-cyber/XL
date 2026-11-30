"""Bot-editable settings stored as JSON in the ``settings`` table."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.models import Setting
from app.utils.money import to_decimal


@dataclass(frozen=True, slots=True)
class FxSnapshot:
    usd_inr: Decimal
    updated_at: datetime
    source: str


class SettingsService:
    """Typed accessors. Env values are used as defaults until the owner overrides them."""

    def __init__(self, session: AsyncSession, config: Settings) -> None:
        self.session = session
        self.config = config

    # ---- raw access
    async def get(self, key: str, default: Any = None) -> Any:
        row = await self.session.get(Setting, key)
        if row is None or row.value is None:
            return default
        return row.value

    async def set(self, key: str, value: Any) -> None:
        stmt = insert(Setting).values(key=key, value=value)
        stmt = stmt.on_conflict_do_update(index_elements=[Setting.key], set_={"value": value})
        await self.session.execute(stmt)
        # keep identity map in sync
        row = await self.session.get(Setting, key)
        if row is not None:
            await self.session.refresh(row)

    async def delete(self, key: str) -> None:
        row = await self.session.get(Setting, key)
        if row is not None:
            await self.session.delete(row)
            await self.session.flush()

    async def get_many(self, keys: list[str]) -> dict[str, Any]:
        rows = (await self.session.execute(select(Setting).where(Setting.key.in_(keys)))).scalars()
        return {r.key: r.value for r in rows}

    async def get_decimal(self, key: str, default: Decimal) -> Decimal:
        value = to_decimal(await self.get(key))
        return default if value is None else value

    async def set_decimal(self, key: str, value: Decimal) -> None:
        await self.set(key, str(value))

    async def get_bool(self, key: str, default: bool) -> bool:
        value = await self.get(key)
        return default if value is None else bool(value)

    async def get_int(self, key: str, default: int) -> int:
        value = await self.get(key)
        try:
            return default if value is None else int(value)
        except (TypeError, ValueError):
            return default

    async def get_str(self, key: str) -> str | None:
        value = await self.get(key)
        return None if value is None else str(value)

    # ---- typed settings
    async def margin_percent(self) -> Decimal:
        return await self.get_decimal("margin_percent", self.config.default_margin_percent)

    async def min_price_per_1000(self) -> Decimal:
        return await self.get_decimal("min_price_per_1000", Decimal(0))

    async def min_order_charge(self) -> Decimal:
        return await self.get_decimal("min_order_charge", Decimal(0))

    async def min_deposit(self) -> Decimal:
        return await self.get_decimal("min_deposit", self.config.min_deposit)

    async def invoice_expiry_minutes(self) -> int:
        return await self.get_int("invoice_expiry_minutes", self.config.invoice_expiry_minutes)

    async def maintenance(self) -> bool:
        return await self.get_bool("maintenance", False)

    async def referral_enabled(self) -> bool:
        return await self.get_bool("referral_enabled", False)

    async def referral_percent(self) -> Decimal:
        return await self.get_decimal("referral_percent", Decimal(5))

    async def low_balance_threshold(self) -> Decimal:
        return await self.get_decimal("low_balance_threshold", Decimal(500))

    async def ticket_autoclose_hours(self) -> int:
        return await self.get_int("ticket_autoclose_hours", 72)

    async def notify_enabled(self, kind: str) -> bool:
        return await self.get_bool(f"notify_{kind}", True)

    async def ordering_paused(self) -> tuple[bool, str | None]:
        value = await self.get("ordering_paused")
        if not value:
            return False, None
        if isinstance(value, dict):
            return True, str(value.get("reason") or "")
        return True, None

    async def pause_ordering(self, reason: str) -> bool:
        """Pause; returns True if it was not paused before."""
        paused, _ = await self.ordering_paused()
        await self.set("ordering_paused", {"reason": reason})
        return not paused

    async def resume_ordering(self) -> None:
        await self.set("ordering_paused", None)

    # ---- FX
    async def fx_mode(self) -> str:
        mode = await self.get_str("fx_mode")
        return mode if mode in {"auto", "manual"} else "auto"

    async def fx_manual_rate(self) -> Decimal | None:
        return to_decimal(await self.get("fx_manual_usd_inr"))

    async def fx_snapshot(self) -> FxSnapshot | None:
        value = await self.get("fx_auto")
        if not isinstance(value, dict):
            return None
        rate = to_decimal(value.get("usd_inr"))
        ts = value.get("updated_at")
        if rate is None or not ts:
            return None
        return FxSnapshot(rate, datetime.fromisoformat(str(ts)), str(value.get("source") or "?"))

    async def save_fx_snapshot(self, snap: FxSnapshot) -> None:
        await self.set(
            "fx_auto",
            {"usd_inr": str(snap.usd_inr), "updated_at": snap.updated_at.isoformat(), "source": snap.source},
        )
