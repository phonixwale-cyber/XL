"""Entry point: config → self-check → workers → long polling. Graceful shutdown on SIGTERM/SIGINT."""

from __future__ import annotations

import asyncio
import logging
import secrets
import sys

import httpx
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError, TelegramUnauthorizedError
from aiogram.fsm.storage.redis import RedisStorage
from aiogram.types import BotFullInfo
from redis.asyncio import Redis

from app.bot.commands import set_default_commands, set_staff_commands
from app.bot.setup import build_dispatcher
from app.bot.texts import t
from app.config import Settings, load_settings
from app.context import AppContext
from app.db.session import create_engine, create_sessionmaker, ping_db
from app.logging_setup import setup_logging
from app.notify import Notifier
from app.payments.base import NetworkConfigError, PaymentNetwork
from app.payments.bep20 import Bep20Network
from app.payments.ton import TonNetwork
from app.payments.trc20 import Trc20Network
from app.payments.watcher import InvoiceExpiryWorker, PaymentWatcher
from app.provider.client import ProviderApiError, ProviderError, ProviderErrorCode, SmmFreeClient
from app.services.fx import CryptoPriceService, FxService, FxUnavailableError
from app.services.settings import SettingsService
from app.services.users import UserService
from app.workers.base import Worker
from app.workers.fx_updater import FxUpdaterWorker
from app.workers.misc import BroadcastWorker, DailyReportWorker, HeartbeatWorker, TicketAutoCloseWorker
from app.workers.orders import PAUSE_KEY, OrderSubmitterWorker, ProviderHealthWorker, StatusPollerWorker
from app.workers.service_sync import ServiceSyncWorker

log = logging.getLogger("app")

POLLING_LOCK_KEY = "polling_lock"
POLLING_LOCK_TTL = 90


def _as_str(value: bytes | str) -> str:
    return value.decode() if isinstance(value, bytes) else value


def build_networks(config: Settings, http: httpx.AsyncClient) -> dict[str, PaymentNetwork]:
    networks: dict[str, PaymentNetwork] = {}
    if config.trc20_configured:
        assert config.trc20_address and config.trongrid_api_key
        networks["trc20"] = Trc20Network(
            config.trc20_address, config.trongrid_api_key.get_secret_value(), http, base_url=config.trongrid_api_url
        )
    if config.bep20_configured:
        assert config.bep20_address
        networks["bep20"] = Bep20Network(
            config.bep20_address,
            config.bsc_rpc_urls,
            http,
            confirmations=config.bsc_confirmations,
            block_range=config.bsc_log_block_range,
        )
    if config.ton_configured:
        assert config.ton_address
        key = config.toncenter_api_key.get_secret_value() if config.toncenter_api_key else None
        networks["ton"] = TonNetwork(config.ton_address, http, api_key=key, base_url=config.toncenter_api_url)
    return networks


async def check_networks(ctx: AppContext) -> list[str]:
    lines: list[str] = []
    for name, network in list(ctx.networks.items()):
        try:
            await network.startup_check()
        except NetworkConfigError as exc:
            log.error("%s disabled: %s", name, exc)
            ctx.networks.pop(name)
            lines.append(t("boot_net_disabled", network=network.label, error=str(exc)))
            continue
        except Exception as exc:
            ctx.network_issues[name] = f"check failed: {type(exc).__name__}"
            lines.append(t("boot_net_paused", network=network.label, error=str(exc)[:120]))
            continue
        lines.append(t("boot_net_ok", network=network.label))
    for name in ("trc20", "bep20", "ton"):
        if name not in ctx.networks and not any(name in line for line in lines):
            lines.append(t("boot_net_missing", network=name.upper()))
    return lines


async def self_check(ctx: AppContext) -> str:
    lines = [t("boot_title", username=ctx.bot_username)]
    if ctx.provider.configured:
        try:
            balance = await ctx.provider.balance()
            lines.append(t("boot_provider_ok", balance=str(balance.balance), currency=balance.currency or ""))
        except ProviderApiError as exc:
            lines.append(t("boot_provider_error", error=exc.message))
            if exc.code == ProviderErrorCode.INVALID_KEY:
                async with ctx.sessionmaker() as session:
                    await SettingsService(session, ctx.config).pause_ordering(PAUSE_KEY)
                    await session.commit()
                lines.append(t("boot_ordering_paused_key"))
        except ProviderError as exc:
            lines.append(t("boot_provider_unreachable", error=str(exc)[:120]))
    else:
        lines.append(t("boot_provider_missing"))
    lines.extend(await check_networks(ctx))
    async with ctx.sessionmaker() as session:
        try:
            if await ctx.fx.is_stale(session):
                await ctx.fx.update(session)
                await session.commit()
            lines.append(t("boot_fx_ok", rate=str(await ctx.fx.usd_inr(session))))
        except FxUnavailableError as exc:
            await session.rollback()
            lines.append(t("boot_fx_missing", error=str(exc)[:120]))
        paused, reason = await SettingsService(session, ctx.config).ordering_paused()
        if paused:
            lines.append(t("boot_ordering_paused", reason=reason or ""))
    if "ton" in ctx.networks and await ctx.prices.try_ton_usd() is None:
        lines.append(t("boot_ton_price_missing"))
    return "\n".join(lines)


async def fetch_me(bot: Bot, attempts: int = 5, delay: float = 5.0) -> BotFullInfo | None:
    """getMe with retries on network errors; a rejected token fails immediately."""
    for attempt in range(1, attempts + 1):
        try:
            return await bot.get_me()
        except TelegramUnauthorizedError:
            log.error("Telegram rejected BOT_TOKEN — check the token from @BotFather")
            return None
        except TelegramNetworkError as exc:
            log.warning("Cannot reach Telegram (attempt %d/%d): %s", attempt, attempts, exc)
        except TelegramAPIError as exc:
            log.error("Telegram error on getMe: %s", exc)
            return None
        if attempt < attempts:
            await asyncio.sleep(delay)
    log.error("Telegram is unreachable; exiting so Docker restarts the bot")
    return None


async def acquire_polling_lock(redis: Redis, token: str, wait: float = 90.0) -> bool:
    deadline = asyncio.get_running_loop().time() + wait
    while True:
        if await redis.set(POLLING_LOCK_KEY, token, nx=True, ex=POLLING_LOCK_TTL):
            return True
        if asyncio.get_running_loop().time() > deadline:
            return False
        await asyncio.sleep(5)


class PollingLockWorker(Worker):
    """Keeps the single-instance lock alive while this process polls."""

    name = "polling_lock"
    interval = 30.0

    def __init__(self, ctx: AppContext, token: str) -> None:
        super().__init__(ctx)
        self.token = token

    async def tick(self) -> float | None:
        current = await self.ctx.redis.get(POLLING_LOCK_KEY)
        if current is None or _as_str(current) == self.token:
            await self.ctx.redis.set(POLLING_LOCK_KEY, self.token, ex=POLLING_LOCK_TTL)
        else:
            log.error("Another bot instance holds the polling lock — only one instance may run")
        return None


def build_workers(ctx: AppContext, lock_token: str) -> list[Worker]:
    submitter = OrderSubmitterWorker(ctx)
    poller = StatusPollerWorker(ctx)
    sync = ServiceSyncWorker(ctx)
    broadcast = BroadcastWorker(ctx)
    workers: list[Worker] = [
        HeartbeatWorker(ctx),
        PollingLockWorker(ctx, lock_token),
        submitter,
        poller,
        sync,
        ProviderHealthWorker(ctx),
        FxUpdaterWorker(ctx),
        InvoiceExpiryWorker(ctx),
        TicketAutoCloseWorker(ctx),
        DailyReportWorker(ctx),
        broadcast,
    ]
    ctx.wake_callbacks.update(
        {
            "order_submitter": submitter.wake,
            "status_poller": poller.wake,
            "service_sync_now": sync.request_sync,
            "broadcast": broadcast.wake,
        }
    )
    for name, network in ctx.networks.items():
        watcher = PaymentWatcher(ctx, network)
        ctx.watchers[name] = watcher
        ctx.wake_callbacks[f"watcher_{name}"] = watcher.wake
        workers.append(watcher)
    return workers


async def run() -> int:
    config = load_settings()
    setup_logging(config.log_level, config.log_dir, config.secret_values())
    engine = create_engine(config.database_url)
    redis = Redis.from_url(config.redis_url)
    http = httpx.AsyncClient(headers={"User-Agent": "smm-reseller-bot/1.0"})
    bot = Bot(config.bot_token.get_secret_value(), default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    try:
        try:
            await ping_db(engine)
        except Exception as exc:
            log.error("Database unavailable: %s", exc)
            return 1
        try:
            await redis.ping()
        except Exception as exc:
            log.error("Redis unavailable: %s", exc)
            return 1
        me = await fetch_me(bot)
        if me is None:
            return 1
        lock_token = secrets.token_hex(8)
        if not await acquire_polling_lock(redis, lock_token):
            log.error("Another instance is already polling (Redis lock held). Run exactly one bot instance.")
            return 1
        sessionmaker = create_sessionmaker(engine)
        provider_key = config.smmfree_api_key.get_secret_value() if config.smmfree_api_key else None
        provider = SmmFreeClient(config.smmfree_api_url, provider_key, http=http)
        ctx = AppContext(
            config=config,
            sessionmaker=sessionmaker,
            redis=redis,
            http=http,
            provider=provider,
            fx=FxService(config, http),
            prices=CryptoPriceService(http),
            bot=bot,
            notifier=Notifier(bot, config, sessionmaker, redis),
            networks=build_networks(config, http),
            bot_username=me.username or "",
        )
        report = await self_check(ctx)
        storage = RedisStorage(redis, state_ttl=7 * 86400, data_ttl=7 * 86400)
        dp = build_dispatcher(storage)
        dp["ctx"] = ctx
        await set_default_commands(bot)
        async with sessionmaker() as session:
            for member in await UserService(session, config).staff():
                await set_staff_commands(bot, member.tg_id, member.role)
        workers = build_workers(ctx, lock_token)
        for worker in workers:
            worker.start()
        await ctx.notifier.to_owners(report)
        log.info("Polling as @%s", ctx.bot_username)
        try:
            await dp.start_polling(
                bot, allowed_updates=dp.resolve_used_update_types(), handle_signals=True, close_bot_session=False
            )
        finally:
            log.info("Shutting down workers...")
            await asyncio.gather(*(w.stop() for w in workers), return_exceptions=True)
            current = await redis.get(POLLING_LOCK_KEY)
            if current is not None and _as_str(current) == lock_token:
                await redis.delete(POLLING_LOCK_KEY)
        return 0
    finally:
        await bot.session.close()
        await http.aclose()
        await redis.aclose()
        await engine.dispose()


def main() -> None:
    sys.exit(asyncio.run(run()))


if __name__ == "__main__":
    main()
