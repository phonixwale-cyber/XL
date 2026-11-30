"""Order state machine: submitter (each provider error, not-sent vs maybe-sent), poller, refunds exactly once."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import httpx
import pytest
import respx
from aiogram.methods import SendMessage
from sqlalchemy import func, select

from app.db.enums import DisabledReason, LedgerType, OrderStatus
from app.db.models import BalanceLedger, Order, ShopService, User
from app.provider.client import OrderState, ProviderOrderStatus
from app.services.orders import (
    OrderingPausedError,
    OrderService,
    PriceChangedError,
    QuantityOutOfRangeError,
    RefundError,
    ServiceUnavailableError,
    compute_cost,
    next_check_delay,
    partial_refund_amount,
)
from app.services.settings import SettingsService
from app.services.wallet import InsufficientFundsError, WalletService
from app.utils.timeutil import utcnow
from app.workers.orders import OrderSubmitterWorker, ProviderHealthWorker, StatusPollerWorker, retry_delay
from tests.conftest import OWNER_TG, USER_TG, create_service, create_user, set_fx

URL = "https://smmfree.test/api/v2"


async def place(ctx, balance: str = "10", qty: int = 1000) -> tuple[int, int]:
    async with ctx.sessionmaker() as s:
        await set_fx(s, ctx.config, "80")
        user = await create_user(s, USER_TG, balance=balance)
        svc = await create_service(s, rate="100")
        order = await OrderService(s, ctx.config, ctx.fx).place(user, svc.id, "https://x.com/a", qty, None)
        await s.commit()
        return order.id, user.id


async def order_and_balance(ctx, order_id: int, user_id: int) -> tuple[Order, Decimal]:
    async with ctx.sessionmaker() as s:
        order = await s.get(Order, order_id)
        user = await s.get(User, user_id)
        assert order is not None and user is not None
        return order, user.balance


def sent_to(ctx, chat_id: int) -> list[str]:
    return [r.text for r in ctx.bot.session.requests if isinstance(r, SendMessage) and r.chat_id == chat_id]


# ------------------------------------------------------------------ pure helpers
def test_helpers():
    assert next_check_delay(timedelta(minutes=1)) == timedelta(minutes=1)
    assert next_check_delay(timedelta(minutes=30)) == timedelta(minutes=2)
    assert next_check_delay(timedelta(hours=2)) == timedelta(minutes=5)
    assert next_check_delay(timedelta(hours=10)) == timedelta(minutes=10)
    assert next_check_delay(timedelta(days=3)) == timedelta(minutes=15)
    assert partial_refund_amount(Decimal("1.88"), 310, 1000) == Decimal("0.58")  # 0.5828 -> rounded down
    assert partial_refund_amount(Decimal("1.88"), 5000, 1000) == Decimal("1.88")
    assert partial_refund_amount(Decimal("1.88"), -5, 1000) == Decimal(0)
    assert retry_delay(1) == timedelta(seconds=5) and retry_delay(10) == timedelta(seconds=120)


async def test_place_validations(ctx):
    async with ctx.sessionmaker() as s:
        await set_fx(s, ctx.config, "80")
        user = await create_user(s, USER_TG, balance="1")
        svc = await create_service(s, rate="100")
        service = OrderService(s, ctx.config, ctx.fx)
        with pytest.raises(QuantityOutOfRangeError):
            await service.place(user, svc.id, "l", 5, None)
        with pytest.raises(ServiceUnavailableError):
            await service.place(user, 999, "l", 1000, None)
        with pytest.raises(PriceChangedError):
            await service.place(user, svc.id, "l", 1000, Decimal("9.99"))
        with pytest.raises(InsufficientFundsError):
            await service.place(user, svc.id, "l", 1000, None)
        assert await s.scalar(select(func.count(Order.id))) == 0  # savepoint rolled back the order row
        with pytest.raises(QuantityOutOfRangeError):
            await service.quote(svc.id, 1)
        with pytest.raises(ServiceUnavailableError):
            await service.quote(999, 1000)
        assert (await service.quote(svc.id, 1000)).charge == Decimal("1.88")
        await SettingsService(s, ctx.config).pause_ordering("x")
        with pytest.raises(OrderingPausedError):
            await service.place(user, svc.id, "l", 1000, None)


async def test_concurrent_orders_cannot_overdraw(ctx):
    import asyncio

    async with ctx.sessionmaker() as s:
        await set_fx(s, ctx.config, "80")
        user = await create_user(s, USER_TG, balance="3")
        svc = await create_service(s, rate="100")

    async def attempt() -> bool:
        async with ctx.sessionmaker() as s:
            u = await s.get(User, user.id)
            try:
                await OrderService(s, ctx.config, ctx.fx).place(u, svc.id, "https://x.com/a", 1000, None)
                await asyncio.sleep(0.05)
                await s.commit()
                return True
            except InsufficientFundsError:
                await s.rollback()
                return False

    results = await asyncio.gather(*[attempt() for _ in range(4)])
    assert results.count(True) == 1  # 1.88 fits once into 3.00
    async with ctx.sessionmaker() as s:
        assert await WalletService(s).audit() == []
        assert await s.scalar(select(func.count(Order.id))) == 1


# ------------------------------------------------------------------ submitter
@respx.mock
async def test_submit_success(ctx):
    oid, uid = await place(ctx)
    route = respx.post(URL).mock(return_value=httpx.Response(200, json={"order": 84291}))
    worker = OrderSubmitterWorker(ctx)
    assert await worker.tick() is None
    order, _ = await order_and_balance(ctx, oid, uid)
    assert order.status == OrderStatus.PROCESSING and order.provider_order_id == 84291
    assert order.next_check_at is not None and order.next_check_at > utcnow() + timedelta(seconds=100)
    body = route.calls.last.request.content.decode()
    assert "service=101" in body and "quantity=1000" in body and "action=add" in body


@pytest.mark.parametrize(
    ("error", "reason_word"),
    [
        ("Incorrect link", "link was rejected"),
        ("Incorrect quantity", "quantity was rejected"),
        ("Incorrect request", "provider rejected"),
        ("Weird error", "provider rejected"),
    ],
)
@respx.mock
async def test_submit_error_reply_fails_and_refunds(ctx, error, reason_word):
    oid, uid = await place(ctx)
    respx.post(URL).mock(return_value=httpx.Response(200, json={"error": error}))
    await OrderSubmitterWorker(ctx).tick()
    order, balance = await order_and_balance(ctx, oid, uid)
    assert order.status == OrderStatus.FAILED and order.refunded_amount == order.charge
    assert balance == Decimal("10.00")
    assert any(reason_word in m for m in sent_to(ctx, USER_TG))


@respx.mock
async def test_incorrect_service_disables_and_requests_sync(ctx):
    oid, uid = await place(ctx)
    respx.post(URL).mock(return_value=httpx.Response(200, json={"error": "Incorrect service ID"}))
    woken: list[str] = []
    ctx.wake_callbacks["service_sync_now"] = lambda: woken.append("sync")
    await OrderSubmitterWorker(ctx).tick()
    order, balance = await order_and_balance(ctx, oid, uid)
    assert order.status == OrderStatus.FAILED and balance == Decimal(10)
    async with ctx.sessionmaker() as s:
        svc = await s.get(ShopService, order.shop_service_id)
        assert svc is not None and not svc.enabled and svc.disabled_reason == DisabledReason.INVALID_SERVICE
    assert woken == ["sync"]


@pytest.mark.parametrize("error", ["Not enough funds", "Invalid API key"])
@respx.mock
async def test_funds_or_key_error_pauses_ordering(ctx, error):
    oid, uid = await place(ctx)
    respx.post(URL).mock(return_value=httpx.Response(200, json={"error": error}))
    delay = await OrderSubmitterWorker(ctx).tick()
    assert delay == 30.0
    order, balance = await order_and_balance(ctx, oid, uid)
    assert order.status == OrderStatus.FAILED and balance == Decimal(10)
    async with ctx.sessionmaker() as s:
        paused, _ = await SettingsService(s, ctx.config).ordering_paused()
    assert paused
    assert any("Ordering paused" in m for m in sent_to(ctx, OWNER_TG))
    assert any("temporarily unavailable" in m for m in sent_to(ctx, USER_TG))
    # while paused, the submitter does not submit
    assert await OrderSubmitterWorker(ctx).tick() == 30.0


@respx.mock
async def test_too_many_requests_requeues(ctx):
    oid, uid = await place(ctx)
    respx.post(URL).mock(return_value=httpx.Response(200, json={"error": "Too many requests"}))
    assert await OrderSubmitterWorker(ctx).tick() == 5.0
    order, balance = await order_and_balance(ctx, oid, uid)
    assert order.status == OrderStatus.QUEUED and order.next_attempt_at is not None
    assert balance == Decimal("8.12")


@pytest.mark.parametrize("exc", [httpx.ConnectError("refused"), httpx.ConnectTimeout("slow")])
@respx.mock
async def test_not_sent_retries_then_fails_after_30_minutes(ctx, exc):
    oid, uid = await place(ctx)
    respx.post(URL).mock(side_effect=exc)
    worker = OrderSubmitterWorker(ctx)
    assert await worker.tick() == 10.0
    order, balance = await order_and_balance(ctx, oid, uid)
    assert order.status == OrderStatus.QUEUED and order.attempts == 1 and balance == Decimal("8.12")
    # simulate 31 minutes of failures
    async with ctx.sessionmaker() as s:
        row = await s.get(Order, oid)
        row.first_attempt_at = utcnow() - timedelta(minutes=31)
        row.next_attempt_at = None
        await s.commit()
    await worker.tick()
    order, balance = await order_and_balance(ctx, oid, uid)
    assert order.status == OrderStatus.FAILED and balance == Decimal(10)


@pytest.mark.parametrize(
    "side_effect",
    [
        httpx.ReadTimeout("t"),
        httpx.WriteTimeout("t"),
        httpx.RemoteProtocolError("dropped"),
        httpx.Response(502, text="bad gateway"),
        httpx.Response(200, text="<html>oops</html>"),
    ],
)
@respx.mock
async def test_maybe_sent_marks_uncertain_without_retry(ctx, side_effect):
    oid, uid = await place(ctx)
    if isinstance(side_effect, httpx.Response):
        route = respx.post(URL).mock(return_value=side_effect)
    else:
        route = respx.post(URL).mock(side_effect=side_effect)
    await OrderSubmitterWorker(ctx).tick()
    order, balance = await order_and_balance(ctx, oid, uid)
    assert order.status == OrderStatus.UNCERTAIN and balance == Decimal("8.12")
    assert route.call_count == 1
    assert any("uncertain" in m for m in sent_to(ctx, OWNER_TG))
    await OrderSubmitterWorker(ctx).tick()
    assert route.call_count == 1  # never retried


async def test_stuck_submitting_becomes_uncertain_on_start(ctx):
    oid, uid = await place(ctx)
    async with ctx.sessionmaker() as s:
        row = await s.get(Order, oid)
        row.status = OrderStatus.SUBMITTING
        await s.commit()
    await OrderSubmitterWorker(ctx).on_start()
    order, _ = await order_and_balance(ctx, oid, uid)
    assert order.status == OrderStatus.UNCERTAIN
    assert any("uncertain" in m for m in sent_to(ctx, OWNER_TG))


async def test_queued_orders_expire_when_paused(ctx):
    oid, uid = await place(ctx)
    async with ctx.sessionmaker() as s:
        row = await s.get(Order, oid)
        row.created_at = utcnow() - timedelta(minutes=31)
        await SettingsService(s, ctx.config).pause_ordering("provider_funds")
        await s.commit()
    await OrderSubmitterWorker(ctx).tick()
    order, balance = await order_and_balance(ctx, oid, uid)
    assert order.status == OrderStatus.FAILED and balance == Decimal(10)


async def test_submitter_without_provider_key(ctx):
    oid, _ = await place(ctx)
    from app.provider.client import SmmFreeClient

    ctx.provider = SmmFreeClient(URL, None, http=ctx.http)
    assert await OrderSubmitterWorker(ctx).tick() == 30.0
    worker = OrderSubmitterWorker(ctx)
    assert await worker.submit(oid, None, "l", 1) is None  # missing shop service -> failed + refunded
    async with ctx.sessionmaker() as s:
        row = await s.get(Order, oid)
        assert row.status == OrderStatus.FAILED and row.refunded_amount == row.charge


# ------------------------------------------------------------------ poller
async def processing_order(ctx) -> tuple[int, int]:
    oid, uid = await place(ctx)
    async with ctx.sessionmaker() as s:
        row = await s.get(Order, oid)
        row.status = OrderStatus.PROCESSING
        row.provider_order_id = 555
        row.submitted_at = utcnow()
        row.next_check_at = utcnow() - timedelta(seconds=1)
        await s.commit()
    return oid, uid


def status_payload(status: str, remains: str = "0", charge: str = "100") -> dict:
    return {"status": status, "remains": remains, "charge": charge, "start_count": "10", "currency": "INR"}


@respx.mock
async def test_poller_completed(ctx):
    oid, uid = await processing_order(ctx)
    respx.post(URL).mock(return_value=httpx.Response(200, json=status_payload("Completed")))
    poller = StatusPollerWorker(ctx)
    poller.spacing = 0
    await poller.tick()
    order, balance = await order_and_balance(ctx, oid, uid)
    assert order.status == OrderStatus.COMPLETED and order.start_count == 10
    assert order.cost == Decimal("1.250000") and order.profit == Decimal("0.630000")
    assert balance == Decimal("8.12")
    assert any("completed" in m for m in sent_to(ctx, USER_TG))


@respx.mock
async def test_poller_partial_refunds_exactly_once(ctx):
    oid, uid = await processing_order(ctx)
    respx.post(URL).mock(return_value=httpx.Response(200, json=status_payload("Partial", remains="310", charge="69")))
    poller = StatusPollerWorker(ctx)
    poller.spacing = 0
    await poller.tick()
    order, balance = await order_and_balance(ctx, oid, uid)
    assert order.status == OrderStatus.PARTIAL and order.refunded_amount == Decimal("0.58")
    assert balance == Decimal("8.70")
    # applying the same terminal status again does nothing
    async with ctx.sessionmaker() as s:
        st = ProviderOrderStatus("Partial", OrderState.PARTIAL, Decimal(69), 10, 310, "INR")
        assert await OrderService(s, ctx.config, ctx.fx).apply_status(oid, st) is None
        await s.commit()
        refunds = await s.scalar(
            select(func.count(BalanceLedger.id)).where(BalanceLedger.type == LedgerType.PARTIAL_REFUND)
        )
        assert refunds == 1
    _, balance = await order_and_balance(ctx, oid, uid)
    assert balance == Decimal("8.70")
    assert any("partially" in m for m in sent_to(ctx, USER_TG))


@pytest.mark.parametrize("word", ["Canceled", "Cancelled", "CANCELED"])
@respx.mock
async def test_poller_canceled_full_refund(ctx, word):
    oid, uid = await processing_order(ctx)
    respx.post(URL).mock(return_value=httpx.Response(200, json=status_payload(word, remains="1000", charge="0")))
    poller = StatusPollerWorker(ctx)
    poller.spacing = 0
    await poller.tick()
    order, balance = await order_and_balance(ctx, oid, uid)
    assert order.status == OrderStatus.CANCELED and balance == Decimal(10) and order.cost == Decimal(0)


async def test_refund_idempotency_key_blocks_double_refund(ctx):
    oid, uid = await processing_order(ctx)
    async with ctx.sessionmaker() as s:
        await WalletService(s).credit(
            uid, Decimal("1.88"), LedgerType.REFUND, idempotency_key=f"refund:order:{oid}:auto"
        )
        await s.commit()
    async with ctx.sessionmaker() as s:
        st = ProviderOrderStatus("Canceled", OrderState.CANCELED, None, None, 1000, "INR")
        event = await OrderService(s, ctx.config, ctx.fx).apply_status(oid, st)
        await s.commit()
    assert event is not None and event.refund == Decimal(0)
    _, balance = await order_and_balance(ctx, oid, uid)
    assert balance == Decimal(10)


@respx.mock
async def test_poller_in_progress_and_unknown(ctx):
    oid, uid = await processing_order(ctx)
    respx.post(URL).mock(return_value=httpx.Response(200, json=status_payload("In progress", remains="500")))
    poller = StatusPollerWorker(ctx)
    poller.spacing = 0
    await poller.tick()
    order, _ = await order_and_balance(ctx, oid, uid)
    assert order.status == OrderStatus.PROCESSING and order.remains == 500 and order.next_check_at > utcnow()
    # unknown status: logged, alert only after 3 days
    async with ctx.sessionmaker() as s:
        service = OrderService(s, ctx.config, ctx.fx)
        st = ProviderOrderStatus("Refunding", OrderState.UNKNOWN, None, None, None, None)
        assert await service.apply_status(oid, st) is None
        row = await s.get(Order, oid)
        row.unknown_status_since = utcnow() - timedelta(days=4)
        await s.flush()
        event = await service.apply_status(oid, st)
        assert event is not None and event.kind == "unknown_stale"
        assert await service.apply_status(oid, st) is None  # alerted once
        await s.commit()
    from app.bot.notifications import notify_order_event

    await notify_order_event(ctx, event)
    assert any("unknown provider status" in m for m in sent_to(ctx, OWNER_TG))


@respx.mock
async def test_poller_errors_back_off(ctx):
    oid, uid = await processing_order(ctx)
    respx.post(URL).mock(return_value=httpx.Response(200, json={"error": "Incorrect order ID"}))
    poller = StatusPollerWorker(ctx)
    poller.spacing = 0
    await poller.tick()
    order, _ = await order_and_balance(ctx, oid, uid)
    assert order.status == OrderStatus.PROCESSING and order.last_error == "Incorrect order ID"
    assert order.next_check_at > utcnow() + timedelta(seconds=90)
    async with ctx.sessionmaker() as s:
        row = await s.get(Order, oid)
        row.next_check_at = utcnow()
        await s.commit()
    respx.post(URL).mock(return_value=httpx.Response(200, json={"error": "Too many requests"}))
    assert await poller.tick() == 120.0
    async with ctx.sessionmaker() as s:
        row = await s.get(Order, oid)
        row.next_check_at = utcnow()
        await s.commit()
    respx.post(URL).mock(side_effect=httpx.ConnectError("x"))
    assert await poller.tick() is None
    order, _ = await order_and_balance(ctx, oid, uid)
    assert "NotSent" in (order.last_error or "")


# ------------------------------------------------------------------ admin-side lifecycle
async def test_admin_refunds_and_uncertain_resolution(ctx):
    oid, uid = await processing_order(ctx)
    async with ctx.sessionmaker() as s:
        service = OrderService(s, ctx.config, ctx.fx)
        assert await service.admin_refund(oid, Decimal("0.50"), uid) == Decimal("0.50")
        with pytest.raises(RefundError):
            await service.admin_refund(oid, Decimal("5"), uid)
        assert await service.admin_refund(oid, None, uid) == Decimal("1.38")
        with pytest.raises(RefundError):
            await service.admin_refund(oid, None, uid)
        with pytest.raises(RefundError):
            await service.admin_refund(9999, None, uid)
        await s.commit()
    _, balance = await order_and_balance(ctx, oid, uid)
    assert balance == Decimal(10)

    oid2, _ = await place(ctx, balance="0")
    async with ctx.sessionmaker() as s:
        service = OrderService(s, ctx.config, ctx.fx)
        with pytest.raises(RefundError):
            await service.admin_refund(oid2, None, uid)  # queued
        event = await service.mark_uncertain(oid2, "timeout")
        assert event is not None
        assert await service.resolve_placed(oid2, 999)
        assert not await service.resolve_placed(oid2, 999)
        row = await s.get(Order, oid2)
        assert row.status == OrderStatus.PROCESSING and row.provider_order_id == 999
        assert await service.force_recheck(oid2)
        row.status = OrderStatus.UNCERTAIN
        await s.flush()
        ev = await service.resolve_not_placed(oid2, uid)
        assert ev is not None and ev.refund == Decimal("1.88")
        assert not await service.force_recheck(oid2)
        await s.commit()
        assert await WalletService(s).audit() == []


def test_compute_cost_variants():
    o = Order(
        quantity=1000,
        provider_rate=Decimal(100),
        fx_rate=Decimal("0.0125"),
        status=OrderStatus.COMPLETED,
        charge=Decimal("1.88"),
        refunded_amount=Decimal(0),
    )
    assert compute_cost(o, "USD") == Decimal("1.250000")
    o.provider_charge = Decimal(80)
    o.provider_currency = "INR"
    assert compute_cost(o, "USD") == Decimal("1.000000")
    o.provider_currency = "USD"
    assert compute_cost(o, "USD") == Decimal("80.000000")
    o.provider_currency = "EUR"
    o.status = OrderStatus.PARTIAL
    o.remains = 500
    assert compute_cost(o, "USD") == Decimal("0.625000")
    o.provider_charge = None
    o.status = OrderStatus.CANCELED
    assert compute_cost(o, "USD") == Decimal(0)
    o.status = OrderStatus.FAILED
    assert compute_cost(o, "USD") == Decimal(0)


# ------------------------------------------------------------------ provider health
@respx.mock
async def test_provider_health_low_balance_and_auto_resume(ctx):
    async with ctx.sessionmaker() as s:
        await SettingsService(s, ctx.config).pause_ordering("provider_funds")
        await s.commit()
    respx.post(URL).mock(return_value=httpx.Response(200, json={"balance": "100", "currency": "INR"}))
    await ProviderHealthWorker(ctx).tick()
    assert any("Low provider balance" in m for m in sent_to(ctx, OWNER_TG))
    async with ctx.sessionmaker() as s:
        assert (await SettingsService(s, ctx.config).ordering_paused())[0]
    respx.post(URL).mock(return_value=httpx.Response(200, json={"balance": "5000", "currency": "INR"}))
    await ProviderHealthWorker(ctx).tick()
    async with ctx.sessionmaker() as s:
        st = SettingsService(s, ctx.config)
        assert not (await st.ordering_paused())[0]
        assert (await st.get("provider_balance"))["balance"] == "5000"
    assert any("resumed" in m for m in sent_to(ctx, OWNER_TG))


@respx.mock
async def test_provider_health_invalid_key_pauses(ctx):
    respx.post(URL).mock(return_value=httpx.Response(200, json={"error": "Invalid API key"}))
    await ProviderHealthWorker(ctx).tick()
    async with ctx.sessionmaker() as s:
        paused, reason = await SettingsService(s, ctx.config).ordering_paused()
    assert paused and reason == "provider_key"
    respx.post(URL).mock(side_effect=httpx.ConnectError("x"))
    assert await ProviderHealthWorker(ctx).tick() is None
