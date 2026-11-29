"""USD/INR exchange rate (auto with fallbacks, or manual) and TON/USD price feeds."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.services.settings import FxSnapshot, SettingsService
from app.utils.money import to_decimal
from app.utils.timeutil import utcnow

log = logging.getLogger(__name__)

FX_STALE_AFTER = timedelta(hours=48)
FX_MAX_JUMP = Decimal("0.25")  # reject a new auto rate that moves more than 25% at once
USD_INR_MIN, USD_INR_MAX = Decimal(30), Decimal(300)


class FxUnavailableError(Exception):
    """No exchange rate is available — pricing must stop."""


class PriceUnavailableError(Exception):
    """No crypto price is available for an asset."""


@dataclass(frozen=True, slots=True)
class PriceSource:
    name: str
    url: str
    parse: Callable[[Any], Any]


def _dig(data: Any, *path: Any) -> Any:
    for key in path:
        if isinstance(key, int):
            if not isinstance(data, list) or len(data) <= key:
                return None
        elif not isinstance(data, dict):
            return None
        data = data[key] if isinstance(key, int) else data.get(key)
    return data


FX_SOURCES: list[PriceSource] = [
    PriceSource(
        "open.er-api.com",
        "https://open.er-api.com/v6/latest/USD",
        lambda j: _dig(j, "rates", "INR") if _dig(j, "result") == "success" else None,
    ),
    PriceSource(
        "frankfurter.dev",
        "https://api.frankfurter.dev/v1/latest?base=USD&symbols=INR",
        lambda j: _dig(j, "rates", "INR"),
    ),
    PriceSource(
        "currency-api (jsdelivr)",
        "https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@latest/v1/currencies/usd.json",
        lambda j: _dig(j, "usd", "inr"),
    ),
    PriceSource(
        "currency-api (pages.dev)",
        "https://latest.currency-api.pages.dev/v1/currencies/usd.json",
        lambda j: _dig(j, "usd", "inr"),
    ),
]

TON_SOURCES: list[PriceSource] = [
    PriceSource(
        "binance",
        "https://api.binance.com/api/v3/ticker/price?symbol=TONUSDT",
        lambda j: _dig(j, "price"),
    ),
    PriceSource(
        "okx",
        "https://www.okx.com/api/v5/market/ticker?instId=TON-USDT",
        lambda j: _dig(j, "data", 0, "last") if str(_dig(j, "code")) == "0" else None,
    ),
    PriceSource(
        "coingecko",
        "https://api.coingecko.com/api/v3/simple/price?ids=the-open-network&vs_currencies=usd",
        lambda j: _dig(j, "the-open-network", "usd"),
    ),
    PriceSource(
        "bybit",
        "https://api.bybit.com/v5/market/tickers?category=spot&symbol=TONUSDT",
        lambda j: _dig(j, "result", "list", 0, "lastPrice") if _dig(j, "retCode") == 0 else None,
    ),
]


async def fetch_from_sources(
    http: httpx.AsyncClient,
    sources: list[PriceSource],
    validate: Callable[[Decimal], bool],
    request_timeout: float = 10.0,
) -> tuple[Decimal, str]:
    errors: list[str] = []
    for src in sources:
        try:
            resp = await http.get(src.url, timeout=request_timeout, headers={"Accept": "application/json"})
            resp.raise_for_status()
            value = to_decimal(src.parse(resp.json()))
        except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
            errors.append(f"{src.name}: {type(exc).__name__}")
            continue
        if value is None or not validate(value):
            errors.append(f"{src.name}: invalid value {value}")
            continue
        return value, src.name
    raise PriceUnavailableError("; ".join(errors) or "no sources configured")


class FxService:
    def __init__(self, config: Settings, http: httpx.AsyncClient, sources: list[PriceSource] | None = None):
        self.config = config
        self.http = http
        self.sources = FX_SOURCES if sources is None else sources

    async def fetch_usd_inr(self, previous: Decimal | None = None) -> tuple[Decimal, str]:
        def valid(v: Decimal) -> bool:
            if not USD_INR_MIN < v < USD_INR_MAX:
                return False
            return not (previous and abs(v - previous) / previous > FX_MAX_JUMP)

        try:
            return await fetch_from_sources(self.http, self.sources, valid)
        except PriceUnavailableError as exc:
            raise FxUnavailableError(str(exc)) from exc

    async def update(self, session: AsyncSession) -> FxSnapshot:
        st = SettingsService(session, self.config)
        current = await st.fx_snapshot()
        rate, source = await self.fetch_usd_inr(current.usd_inr if current else None)
        snap = FxSnapshot(rate, utcnow(), source)
        await st.save_fx_snapshot(snap)
        log.info("FX updated: USD/INR=%s (%s)", rate, source)
        return snap

    async def usd_inr(self, session: AsyncSession) -> Decimal:
        st = SettingsService(session, self.config)
        if await st.fx_mode() == "manual":
            manual = await st.fx_manual_rate()
            if manual and manual > 0:
                return manual
        snap = await st.fx_snapshot()
        if snap is None:
            raise FxUnavailableError("no USD/INR rate stored yet")
        return snap.usd_inr

    async def inr_to_shop(self, session: AsyncSession) -> Decimal:
        """Multiplier converting INR to the shop currency."""
        if self.config.shop_currency == "INR":
            return Decimal(1)
        return Decimal(1) / await self.usd_inr(session)

    async def usd_to_shop(self, session: AsyncSession) -> Decimal:
        if self.config.shop_currency == "USD":
            return Decimal(1)
        return await self.usd_inr(session)

    async def is_stale(self, session: AsyncSession) -> bool:
        st = SettingsService(session, self.config)
        if await st.fx_mode() == "manual" and await st.fx_manual_rate():
            return False
        snap = await st.fx_snapshot()
        return snap is None or utcnow() - snap.updated_at > FX_STALE_AFTER


class CryptoPriceService:
    """TON/USD from independent exchanges with fallback, cached briefly."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        sources: list[PriceSource] | None = None,
        cache_ttl: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.http = http
        self.sources = TON_SOURCES if sources is None else sources
        self.cache_ttl = cache_ttl
        self._clock = clock
        self._cache: tuple[float, Decimal, str] | None = None

    async def ton_usd(self) -> tuple[Decimal, str]:
        now = self._clock()
        if self._cache and now - self._cache[0] < self.cache_ttl:
            return self._cache[1], self._cache[2]
        price, source = await fetch_from_sources(
            self.http, self.sources, lambda v: Decimal("0.01") < v < Decimal(10000)
        )
        self._cache = (now, price, source)
        return price, source

    async def try_ton_usd(self) -> Decimal | None:
        try:
            return (await self.ton_usd())[0]
        except PriceUnavailableError as exc:
            log.warning("TON price unavailable: %s", exc)
            return None

    async def rate_in_shop(self, session: AsyncSession, fx: FxService, asset: str) -> Decimal:
        """Shop-currency value of one unit of ``asset`` (USDT or TON)."""
        try:
            usd_to_shop = await fx.usd_to_shop(session)
        except FxUnavailableError as exc:
            raise PriceUnavailableError(str(exc)) from exc
        if asset == "USDT":
            return usd_to_shop
        if asset == "TON":
            ton, _ = await self.ton_usd()
            return ton * usd_to_shop
        raise PriceUnavailableError(f"unknown asset {asset}")
