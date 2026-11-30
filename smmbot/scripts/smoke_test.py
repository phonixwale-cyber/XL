"""Read-only smoke test against the real `.env`: prints a PASS / FAIL / SKIP table.

Checks: bot token (getMe), PostgreSQL (+ migration head), Redis, smmfree balance + services,
TronGrid, every BSC RPC URL (incl. eth_getLogs), toncenter, every FX source and every TON price source.
Nothing is written anywhere (no messages sent, no orders placed, no DB writes).

Usage:  python -m scripts.smoke_test      (Docker: docker compose run --rm bot python -m scripts.smoke_test)
"""

from __future__ import annotations

import asyncio
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal

import httpx
from aiogram import Bot
from redis.asyncio import Redis
from sqlalchemy import text

from app.config import Settings, load_settings
from app.db.session import create_engine
from app.payments.bep20 import USDT_BEP20, Bep20Network
from app.payments.ton import TonNetwork
from app.payments.trc20 import Trc20Network
from app.provider.client import SmmFreeClient
from app.services.fx import FX_SOURCES, TON_SOURCES, USD_INR_MAX, USD_INR_MIN, PriceSource, fetch_from_sources

PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"


@dataclass
class Result:
    name: str
    status: str
    detail: str
    required: bool = True


Check = Callable[[], Awaitable[str]]


async def run_check(name: str, check: Check, *, required: bool = True) -> Result:
    start = time.monotonic()
    try:
        detail = await asyncio.wait_for(check(), timeout=45)
    except SkipError as exc:
        return Result(name, SKIP, str(exc), required)
    except Exception as exc:
        return Result(name, FAIL, f"{type(exc).__name__}: {str(exc)[:160]}", required)
    return Result(name, PASS, f"{detail} ({time.monotonic() - start:.1f}s)", required)


class SkipError(Exception):
    pass


def checks(settings: Settings, http: httpx.AsyncClient) -> list[tuple[str, Check, bool]]:
    out: list[tuple[str, Check, bool]] = []

    async def telegram() -> str:
        bot = Bot(settings.bot_token.get_secret_value())
        try:
            me = await bot.get_me()
        finally:
            await bot.session.close()
        return f"@{me.username}"

    async def database() -> str:
        engine = create_engine(settings.database_url, pool_size=1)
        try:
            async with engine.connect() as conn:
                version = (await conn.execute(text("SHOW server_version"))).scalar()
                try:
                    head = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar()
                except Exception:
                    head = "not migrated yet"
        finally:
            await engine.dispose()
        return f"PostgreSQL {version}, migration {head}"

    async def redis_check() -> str:
        client = Redis.from_url(settings.redis_url)
        try:
            pong = await client.ping()
            info = await client.info("server")
        finally:
            await client.aclose()
        return f"ping={pong}, Redis {info.get('redis_version')}"

    out += [("Telegram getMe", telegram, True), ("PostgreSQL", database, True), ("Redis", redis_check, True)]

    async def provider() -> str:
        if settings.smmfree_api_key is None:
            raise SkipError("SMMFREE_API_KEY not set")
        client = SmmFreeClient(settings.smmfree_api_url, settings.smmfree_api_key.get_secret_value(), http=http)
        balance = await client.balance()
        services = await client.services()
        return f"balance {balance.balance} {balance.currency or '?'}, {len(services)} services"

    out.append(("smmfree balance + services", provider, True))

    async def trongrid() -> str:
        if not settings.trc20_configured:
            raise SkipError("TRC20_ADDRESS / TRONGRID_API_KEY not set")
        assert settings.trc20_address and settings.trongrid_api_key
        net = Trc20Network(
            settings.trc20_address,
            settings.trongrid_api_key.get_secret_value(),
            http,
            base_url=settings.trongrid_api_url,
        )
        await net.startup_check()
        result = await net.fetch_incoming(None)
        return f"USDT decimals OK, {len(result.transfers)} recent incoming transfers"

    out.append(("TronGrid (USDT-TRC20)", trongrid, False))

    if settings.bsc_rpc_urls and settings.bep20_address:
        for idx, url in enumerate(settings.bsc_rpc_urls):

            async def bsc(url: str = url) -> str:
                assert settings.bep20_address
                net = Bep20Network(
                    settings.bep20_address,
                    [url],
                    http,
                    confirmations=settings.bsc_confirmations,
                    block_range=settings.bsc_log_block_range,
                )
                await net.startup_check()
                head = await net.head()
                logs = await net.rpc(
                    "eth_getLogs", [{"fromBlock": hex(head - 50), "toBlock": hex(head - 40), "address": USDT_BEP20}]
                )
                return f"chain 56, block {head}, eth_getLogs OK ({len(logs or [])} logs in 10 blocks)"

            out.append((f"BSC RPC #{idx + 1}", bsc, False))
    else:

        async def bsc_skip() -> str:
            raise SkipError("BEP20_ADDRESS / BSC_RPC_URLS not set")

        out.append(("BSC RPC", bsc_skip, False))

    async def toncenter() -> str:
        if not settings.ton_configured:
            raise SkipError("TON_ADDRESS not set")
        assert settings.ton_address
        key = settings.toncenter_api_key.get_secret_value() if settings.toncenter_api_key else None
        net = TonNetwork(settings.ton_address, http, api_key=key, base_url=settings.toncenter_api_url)
        await net.startup_check()
        await net.fetch_incoming(None)
        return "address OK" + ("" if key else " (no TONCENTER_API_KEY: limited to ~1 request/second)")

    out.append(("toncenter (TON)", toncenter, False))

    def source_check(src: PriceSource, low: Decimal, high: Decimal) -> Check:
        async def check() -> str:
            value, _ = await fetch_from_sources(http, [src], lambda v: low < v < high)
            return str(value)

        return check

    for src in FX_SOURCES:
        out.append((f"FX USD/INR · {src.name}", source_check(src, USD_INR_MIN, USD_INR_MAX), False))
    for src in TON_SOURCES:
        out.append((f"TON/USD · {src.name}", source_check(src, Decimal("0.01"), Decimal(10000)), False))
    return out


def print_table(results: list[Result]) -> None:
    width = max(len(r.name) for r in results) + 2
    print(f"{'CHECK'.ljust(width)}STATUS  DETAIL")
    print("-" * (width + 60))
    for r in results:
        print(f"{r.name.ljust(width)}{r.status.ljust(8)}{r.detail}")


async def main() -> int:
    settings = load_settings()
    async with httpx.AsyncClient(headers={"User-Agent": "smm-reseller-bot-smoke/1.0"}) as http:
        results = [await run_check(name, check, required=req) for name, check, req in checks(settings, http)]
    print_table(results)
    fx_ok = settings.shop_currency == "INR" or any(r.status == PASS for r in results if r.name.startswith("FX "))
    ton_ok = not settings.ton_configured or any(r.status == PASS for r in results if r.name.startswith("TON/USD"))
    failed_required = [r for r in results if r.required and r.status == FAIL]
    print()
    if not fx_ok:
        print("⚠ No FX source answered: set a manual USD/INR rate in /admin → Pricing, or allow outbound HTTPS.")
    if not ton_ok:
        print("⚠ No TON price source answered: TON deposits will stay hidden.")
    if failed_required:
        print("RESULT: FAIL —", ", ".join(r.name for r in failed_required))
        return 1
    optional_failed = [r.name for r in results if not r.required and r.status == FAIL]
    if optional_failed:
        print("RESULT: PASS with warnings —", ", ".join(optional_failed))
    else:
        print("RESULT: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
