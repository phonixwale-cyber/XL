"""Infrastructure: callback_data limits, middlewares, error handler, notifier, workers, startup, migrations."""

from __future__ import annotations

import asyncio
import os
from decimal import Decimal
from typing import Any

import httpx
import pytest
import respx
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramNetworkError, TelegramRetryAfter
from aiogram.methods import AnswerCallbackQuery, SendMessage
from aiogram.types import ErrorEvent
from sqlalchemy import select

from app.bot.callbacks import AdmCb, CatCb, DepCb, MenuCb, MyOrdCb, OrdCb, StTkCb, SvcCb, TkCb
from app.bot.errors import on_error
from app.bot.middlewares import ThrottleMiddleware
from app.bot.texts import Html, all_labels, t
from app.bot.utils import answer_cb, kb, nav_row, paginate
from app.db.models import User
from app.notify import RateLimiter
from app.services.settings import FxSnapshot, SettingsService
from app.utils.timeutil import utcnow
from app.workers.base import Worker
from tests.conftest import OWNER_TG, USER_TG, create_user
from tests.harness import callback_update, message_update

BIG = 2**31 - 1


def mounted(update: Any, bot: Any) -> Any:
    """Re-validate an update with the bot in context, as the Dispatcher does."""
    from aiogram.types import Update

    return Update.model_validate(update.model_dump(), context={"bot": bot})


LONG_ID = 10**18


# ------------------------------------------------------------------ callback data ≤ 64 bytes
WORST_CASES = [
    MenuCb(a="catalog"),
    CatCb(a="c", plat="a" * 8, cat=BIG, page=9999),
    SvcCb(a="v", id=BIG, page=9999),
    OrdCb(a="cf", tok="A" * 8),
    MyOrdCb(a="rf", id=LONG_ID, page=9999),
    DepCb(a="amt", net="bep20", amt="100000", inv=LONG_ID),
    TkCb(a="cat", id=LONG_ID, cat="payment", page=9999),
    StTkCb(a="qrd", id=LONG_ID, q="unassigned", page=9999, x=BIG),
    AdmCb(s="sv", a="catm", id=LONG_ID, page=9999, v="a" * 8),
    AdmCb(s="us", a="exp", id=LONG_ID, page=9999, v="deposits"),
]


@pytest.mark.parametrize("data", WORST_CASES, ids=lambda d: d.pack()[:20])
def test_callback_data_fits_64_bytes(data):
    assert len(data.pack().encode()) <= 64


def test_draft_token_length_is_bounded():
    import secrets

    tok = secrets.token_urlsafe(6)
    assert len(OrdCb(a="cf", tok=tok).pack().encode()) <= 64


async def test_every_button_sent_during_tests_fits(h):
    """Render several screens and check every callback_data actually produced."""
    from tests.conftest import create_service

    async with h.ctx.sessionmaker() as s:
        await create_service(s)
    produced: list[str] = []
    for upd in (
        message_update(USER_TG, "/new"),
        message_update(USER_TG, "/deposit"),
        message_update(USER_TG, "/support"),
        message_update(OWNER_TG, "/admin"),
        message_update(OWNER_TG, "/tickets"),
    ):
        reqs = await h.feed(upd)
        for r in reqs:
            markup = getattr(r, "reply_markup", None)
            for row in getattr(markup, "inline_keyboard", None) or []:
                produced += [b.callback_data for b in row if b.callback_data]
    assert produced and all(len(d.encode()) <= 64 for d in produced)


# ------------------------------------------------------------------ texts & utils
def test_texts_escape_user_values():
    assert t("search_none", query="<script>").count("&lt;script&gt;") == 1
    assert "<b>x</b>" in t("search_none", query=Html("<b>x</b>"))
    assert t("btn_help") in all_labels("btn_help")
    from app.bot.texts import LANGUAGES

    assert t("btn_help", lang="xx") == LANGUAGES["en"]["btn_help"]


def test_utils_pagination_and_nav():
    items, page, pages = paginate(list(range(20)), 5)
    assert page == 2 and pages == 3 and items == [16, 17, 18, 19]
    assert nav_row(0, 1, lambda p: MenuCb(a="home")) == []
    row = nav_row(1, 3, lambda p: CatCb(a="p", page=p))
    assert len(row) == 3
    markup = kb([("A", "https://example.com"), ("B", "raw:data")])
    assert markup.inline_keyboard[0][0].url == "https://example.com"
    assert markup.inline_keyboard[0][1].callback_data == "raw:data"


async def test_answer_cb_swallows_too_old(h):
    from aiogram.types import CallbackQuery

    h.session.fail_next(TelegramBadRequest(method=None, message="query is too old and response timeout expired"))
    cq = callback_update(USER_TG, "x").callback_query
    assert isinstance(cq, CallbackQuery)
    await answer_cb(cq.as_(h.bot), "hi")


# ------------------------------------------------------------------ middlewares
async def test_throttle_middleware(ctx):
    mw = ThrottleMiddleware(limit=2, window=5)
    calls: list[int] = []

    async def handler(event: Any, data: dict[str, Any]) -> str:
        calls.append(1)
        return "ok"

    from aiogram.types import User as TgUser

    user = TgUser(id=USER_TG, is_bot=False, first_name="x")
    upd = mounted(message_update(USER_TG, "hi"), ctx.bot)
    data = {"ctx": ctx, "event_from_user": user}
    for _ in range(4):
        await mw(handler, upd.as_(ctx.bot), data)
    assert len(calls) == 2
    sent = [r for r in ctx.bot.session.requests if isinstance(r, SendMessage)]
    assert len(sent) == 1 and t("too_fast") in sent[0].text
    cb = mounted(callback_update(USER_TG, "x"), ctx.bot)
    await mw(handler, cb, data)
    assert any(isinstance(r, AnswerCallbackQuery) for r in ctx.bot.session.requests)
    # owners are never throttled
    owner = TgUser(id=OWNER_TG, is_bot=False, first_name="o")
    for _ in range(5):
        await mw(handler, upd, {"ctx": ctx, "event_from_user": owner})
    assert len(calls) == 7


async def test_bot_senders_are_ignored(h):
    from aiogram.types import Chat, Message, Update
    from aiogram.types import User as TgUser

    msg = Message(
        message_id=1,
        date=utcnow(),
        chat=Chat(id=99, type="private"),
        from_user=TgUser(id=99, is_bot=True, first_name="bot"),
        text="/start",
    )
    assert await h.feed(Update(update_id=999999, message=msg)) == []


async def test_edited_messages_are_ignored(h):
    from aiogram.types import Update

    upd = message_update(USER_TG, "/start")
    edited = Update(update_id=upd.update_id + 100000, edited_message=upd.message)
    assert await h.feed(edited) == []


# ------------------------------------------------------------------ error handler
async def test_global_error_handler(h):
    upd = message_update(USER_TG, "/start").as_(h.bot)
    event = ErrorEvent(update=upd, exception=RuntimeError("boom test-provider-key"))
    assert await on_error(event, h.ctx) is True
    log_msgs = [r for r in h.session.requests if isinstance(r, SendMessage) and r.chat_id == h.ctx.config.log_chat_id]
    assert log_msgs and "boom" in log_msgs[0].text and "test-provider-key" not in log_msgs[0].text
    user_msgs = [r for r in h.session.requests if isinstance(r, SendMessage) and r.chat_id == USER_TG]
    assert user_msgs and t("error_generic") in user_msgs[0].text
    # throttled: a second error within a minute does not spam the log chat
    await on_error(ErrorEvent(update=upd, exception=RuntimeError("again")), h.ctx)
    log_msgs2 = [r for r in h.session.requests if isinstance(r, SendMessage) and r.chat_id == h.ctx.config.log_chat_id]
    assert len(log_msgs2) == 1
    # ignorable errors
    before = len(h.session.requests)
    await on_error(
        ErrorEvent(update=upd, exception=TelegramBadRequest(method=None, message="message is not modified")), h.ctx
    )
    assert len(h.session.requests) == before
    # callback errors answer with an alert
    cb = callback_update(USER_TG, "x").as_(h.bot)
    await on_error(ErrorEvent(update=cb, exception=ValueError("x")), h.ctx)
    assert any(isinstance(r, AnswerCallbackQuery) and r.show_alert for r in h.session.requests)


async def test_error_handler_marks_blocked_and_spike_alert(h):
    async with h.ctx.sessionmaker() as s:
        await create_user(s, USER_TG)
    upd = message_update(USER_TG, "/start").as_(h.bot)
    await on_error(ErrorEvent(update=upd, exception=TelegramForbiddenError(method=None, message="blocked")), h.ctx)
    async with h.ctx.sessionmaker() as s:
        assert (await s.execute(select(User).where(User.tg_id == USER_TG))).scalar_one().bot_blocked
    await h.ctx.redis.set("errlog:count", 19)
    await on_error(ErrorEvent(update=upd, exception=RuntimeError("x")), h.ctx)
    assert any(
        isinstance(r, SendMessage) and r.chat_id == OWNER_TG and "Error spike" in r.text for r in h.session.requests
    )


async def test_handler_exception_goes_through_error_router(h, monkeypatch):
    from app.bot.routers import common

    async def broken(*args: Any, **kwargs: Any) -> str:
        raise RuntimeError("handler crashed")

    monkeypatch.setattr(common, "help_text", broken)
    reqs = await h.send(USER_TG, "/help")
    assert any(isinstance(r, SendMessage) and t("error_generic") in r.text for r in reqs)


# ------------------------------------------------------------------ notifier
async def test_notifier_retry_after_forbidden_and_split(ctx):
    async with ctx.sessionmaker() as s:
        await create_user(s, USER_TG)
    session = ctx.bot.session
    session.fail_next(TelegramRetryAfter(method=None, message="flood", retry_after=0))
    assert await ctx.notifier.to_user(USER_TG, "hello") is not None
    session.fail_next(TelegramForbiddenError(method=None, message="blocked"))
    assert await ctx.notifier.to_user(USER_TG, "hello") is None
    async with ctx.sessionmaker() as s:
        assert (await s.execute(select(User).where(User.tg_id == USER_TG))).scalar_one().bot_blocked
    session.fail_next(TelegramBadRequest(method=None, message="chat not found"))
    assert await ctx.notifier.to_user(USER_TG, "x") is None
    session.fail_next(TelegramNetworkError(method=None, message="timeout"))
    assert await ctx.notifier.to_user(USER_TG, "x") is not None
    before = len(session.requests)
    await ctx.notifier.to_user(USER_TG, "line\n" * 2000)
    assert len(session.requests) - before >= 3
    assert await ctx.notifier.send(USER_TG, "doc", document=("a.csv", b"x,y")) is not None
    assert await ctx.notifier.send(USER_TG, "photo", photo=b"\x89PNG") is not None


async def test_notifier_owner_alert_dedupe_and_staff(ctx):
    assert await ctx.notifier.to_owners("alert", key="k1") == 1
    assert await ctx.notifier.to_owners("alert", key="k1") == 0
    assert await ctx.notifier.to_staff("staff msg") is not None
    assert await ctx.notifier.to_log("log msg") is not None
    async with ctx.sessionmaker() as s:
        await SettingsService(s, ctx.config).set("notify_deposits", False)
        await s.commit()
    assert await ctx.notifier.to_log("muted", kind="deposits") is None
    assert await ctx.notifier.to_staff_members("hi staff") >= 1


async def test_rate_limiter_waits():
    limiter = RateLimiter(2, window=0.2)
    start = asyncio.get_running_loop().time()
    for _ in range(3):
        await limiter.acquire(-1)
    assert asyncio.get_running_loop().time() - start >= 0.15


# ------------------------------------------------------------------ worker base
class CountingWorker(Worker):
    name = "counting"
    interval = 0.01

    def __init__(self, ctx: Any, fail_first: bool = False) -> None:
        super().__init__(ctx)
        self.ticks = 0
        self.fail_first = fail_first

    async def tick(self) -> float | None:
        self.ticks += 1
        if self.fail_first and self.ticks == 1:
            raise RuntimeError("first tick fails")
        return 0.01


async def test_worker_loop_survives_errors_and_stops(ctx):
    worker = CountingWorker(ctx, fail_first=True)
    worker.interval = 0.001
    worker.start()
    for _ in range(100):
        await asyncio.sleep(0.02)
        if worker.ticks >= 3:
            break
    worker.wake()
    await worker.stop(grace=1)
    assert worker.ticks >= 3 and worker._task is not None and worker._task.done()
    idle = CountingWorker(ctx)
    await idle.stop()  # never started: no-op


# ------------------------------------------------------------------ service sync & fx workers
@respx.mock
async def test_service_sync_worker(ctx):
    from app.workers.service_sync import ServiceSyncWorker, last_sync_time

    respx.post("https://smmfree.test/api/v2").mock(
        return_value=httpx.Response(
            200, json=[{"service": 1, "name": "Instagram Followers", "rate": "10", "min": "10", "max": "100"}]
        )
    )
    worker = ServiceSyncWorker(ctx)
    delay = await worker.tick()
    assert delay == 6 * 3600 and await last_sync_time(ctx) is not None
    assert await worker.tick() > 3600  # not again within 6 hours
    worker.request_sync()
    assert worker.sync_requested
    assert await worker.tick() > 0 and worker.sync_requested  # still under the hourly floor -> postponed


async def test_fx_worker_alerts_when_stale(ctx):
    from app.workers.fx_updater import FxUpdaterWorker

    delay = await FxUpdaterWorker(ctx).tick()  # no sources -> fails, no rate -> owner alert
    assert delay == 1800
    assert any(
        isinstance(r, SendMessage) and r.chat_id == OWNER_TG and "Exchange rate" in r.text
        for r in ctx.bot.session.requests
    )
    async with ctx.sessionmaker() as s:
        await SettingsService(s, ctx.config).save_fx_snapshot(FxSnapshot(Decimal(80), utcnow(), "t"))
        await s.commit()
    assert await FxUpdaterWorker(ctx).tick() > 3600


# ------------------------------------------------------------------ startup / main helpers
@respx.mock
async def test_self_check_reports_and_pauses_on_bad_key(ctx):
    from app import main

    respx.post("https://smmfree.test/api/v2").mock(return_value=httpx.Response(200, json={"error": "Invalid API key"}))
    respx.post("https://trongrid.test/wallet/triggerconstantcontract").mock(
        return_value=httpx.Response(200, json={"constant_result": ["0" * 63 + "6"]})
    )
    respx.post("https://rpc1.test").mock(side_effect=httpx.ConnectError("down"))
    respx.post("https://rpc2.test").mock(side_effect=httpx.ConnectError("down"))
    respx.get("https://toncenter.test/api/v2/getAddressBalance").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": "1"})
    )
    ctx.networks["ton"].min_interval = 0
    ctx.networks["bep20"].backoff = 0
    report = await main.self_check(ctx)
    assert "Invalid API key" in report and "Ordering paused" in report
    assert "TRC20" in report and "paused until reachable" in report
    assert "bep20" in ctx.network_issues and "trc20" not in ctx.network_issues
    async with ctx.sessionmaker() as s:
        assert (await SettingsService(s, ctx.config).ordering_paused())[0]


@respx.mock
async def test_check_networks_disables_on_decimals_mismatch(ctx):
    from app import main

    respx.post("https://trongrid.test/wallet/triggerconstantcontract").mock(
        return_value=httpx.Response(200, json={"constant_result": ["0" * 62 + "12"]})
    )
    ctx.networks = {"trc20": ctx.networks["trc20"]}
    lines = await main.check_networks(ctx)
    assert "trc20" not in ctx.networks and any("disabled" in line for line in lines)
    assert any("not configured" in line for line in lines)


async def test_build_networks_and_workers(ctx, config):
    from app import main
    from tests.conftest import make_settings

    nets = main.build_networks(config, ctx.http)
    assert set(nets) == {"trc20", "bep20", "ton"}
    bare = make_settings(trc20_address="", bep20_address="", ton_address="")
    assert main.build_networks(bare, ctx.http) == {}
    workers = main.build_workers(ctx, "token")
    names = {w.name for w in workers}
    assert {"order_submitter", "status_poller", "service_sync", "watcher_trc20", "broadcast", "heartbeat"} <= names
    assert {"order_submitter", "broadcast", "watcher_ton", "service_sync_now"} <= set(ctx.wake_callbacks)
    ctx.wake("order_submitter")
    ctx.wake("missing")  # unknown names are ignored


async def test_polling_lock(ctx):
    from app import main

    assert await main.acquire_polling_lock(ctx.redis, "a", wait=0)
    assert not await main.acquire_polling_lock(ctx.redis, "b", wait=0)
    worker = main.PollingLockWorker(ctx, "a")
    await worker.tick()
    assert await ctx.redis.ttl(main.POLLING_LOCK_KEY) > 0
    other = main.PollingLockWorker(ctx, "b")
    await other.tick()  # logs an error, does not steal the lock
    assert (await ctx.redis.get(main.POLLING_LOCK_KEY)) == b"a"


async def test_run_exits_cleanly_when_dependencies_fail(monkeypatch):
    from app import main
    from tests.conftest import make_settings

    monkeypatch.setattr(main, "load_settings", lambda: make_settings(database_url="postgresql://u:p@127.0.0.1:1/x"))
    assert await main.run() == 1
    monkeypatch.setattr(main, "load_settings", lambda: make_settings(redis_url="redis://127.0.0.1:1/0"))
    assert await main.run() == 1


# ------------------------------------------------------------------ migrations
async def test_alembic_upgrade_matches_models():
    """`alembic upgrade head` on an empty database produces exactly the ORM schema."""
    from alembic import command
    from alembic.autogenerate import compare_metadata
    from alembic.config import Config
    from alembic.migration import MigrationContext
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.db.models import Base

    url = os.environ.get("TEST_MIGRATION_DATABASE_URL", "postgresql+asyncpg://postgres@localhost:5432/smm_migr")
    engine = create_async_engine(url)
    async with engine.begin() as conn:

        def reset(sync_conn: Any) -> None:
            from sqlalchemy import text

            sync_conn.execute(text("DROP SCHEMA public CASCADE"))
            sync_conn.execute(text("CREATE SCHEMA public"))

        await conn.run_sync(reset)

    def upgrade(sync_conn: Any) -> list[Any]:
        cfg = Config("alembic.ini")
        cfg.attributes["connection"] = sync_conn
        cfg.attributes["skip_logging"] = True
        command.upgrade(cfg, "head")
        return compare_metadata(MigrationContext.configure(sync_conn), Base.metadata)

    async with engine.begin() as conn:
        diff = await conn.run_sync(upgrade)
    await engine.dispose()
    assert diff == []


def test_probe_summary():
    from scripts.probe_provider import summarize

    info = summarize(
        [
            {"service": 1, "name": "a", "rate": "1", "min": "1", "max": "2", "type": "Default"},
            {"service": 2, "name": "b", "rate": "x", "min": "1", "max": "2"},
        ]
    )
    assert info["rows"] == 2 and info["parsed"] == 1 and info["skipped"] == 1
    assert info["fields"]["service"] == 2 and info["types"]["Default"] == 1


async def test_fetch_me_retries_and_token_rejection(ctx):
    from aiogram.exceptions import TelegramUnauthorizedError

    from app import main

    ctx.bot.session.fail_next(TelegramNetworkError(method=None, message="dns"))
    me = await main.fetch_me(ctx.bot, attempts=2, delay=0)
    assert me is not None and me.username == "testbot"
    ctx.bot.session.fail_next(TelegramUnauthorizedError(method=None, message="Unauthorized"))
    assert await main.fetch_me(ctx.bot, attempts=2, delay=0) is None
    for _ in range(2):
        ctx.bot.session.fail_next(TelegramNetworkError(method=None, message="dns"))
    assert await main.fetch_me(ctx.bot, attempts=2, delay=0) is None
    ctx.bot.session.fail_next(TelegramBadRequest(method=None, message="weird"))
    assert await main.fetch_me(ctx.bot, attempts=2, delay=0) is None
