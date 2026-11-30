from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import httpx
import pytest
import respx

from app.services.fx import (
    FX_SOURCES,
    TON_SOURCES,
    CryptoPriceService,
    FxService,
    FxUnavailableError,
    PriceSource,
    PriceUnavailableError,
)
from app.services.pricing import (
    PricingLossError,
    PricingService,
    build_quote,
    compute_charge,
    compute_price_per_1000,
    resolve_margin,
)
from app.services.settings import FxSnapshot, SettingsService
from app.utils.timeutil import utcnow
from tests.conftest import create_service, make_settings, set_fx


def test_resolve_margin_precedence():
    assert resolve_margin(Decimal(10), Decimal(20), Decimal(50)) == Decimal(10)
    assert resolve_margin(None, Decimal(20), Decimal(50)) == Decimal(20)
    assert resolve_margin(None, None, Decimal(50)) == Decimal(50)
    assert resolve_margin(Decimal(0), Decimal(20), Decimal(50)) == Decimal(0)


def test_price_formula_and_rounding_up():
    # 100 INR/1000 at 1/80 USD with 50% margin = 1.875 USD per 1000
    price = compute_price_per_1000(Decimal(100), Decimal(1) / Decimal(80), Decimal(50), Decimal(0))
    assert price == Decimal("1.8750")
    # odd amounts round UP
    p2 = compute_price_per_1000(Decimal("33.33"), Decimal(1) / Decimal(83), Decimal(50), Decimal(0))
    assert p2 == Decimal("0.6024")  # 0.60234... -> 0.6024
    assert compute_charge(Decimal("1.875"), 1000, Decimal(0)) == Decimal("1.88")
    assert compute_charge(Decimal("1.875"), 333, Decimal(0)) == Decimal("0.63")  # 0.624375 -> 0.63
    assert compute_charge(Decimal("0.0001"), 1, Decimal(0)) == Decimal("0.01")


def test_floors():
    price = compute_price_per_1000(Decimal(1), Decimal(1), Decimal(0), Decimal("2.5"))
    assert price == Decimal("2.5000")
    assert compute_charge(Decimal(1), 100, Decimal("0.50")) == Decimal("0.50")
    assert compute_charge(Decimal(10), 1000, Decimal("0.50")) == Decimal("10.00")


def test_build_quote_inr_shop():
    q = build_quote(
        shop_service_id=1,
        quantity=1000,
        currency="INR",
        provider_rate=Decimal(100),
        fx=Decimal(1),
        margin=Decimal(50),
        min_price_per_1000=Decimal(0),
        min_charge=Decimal(0),
    )
    assert q.price_per_1000 == Decimal("150.0000") and q.charge == Decimal("150.00") and q.cost == Decimal(100)
    assert q.profit == Decimal(50)


async def test_pricing_service_overrides_and_loss_guard(session, config, fx):
    await set_fx(session, config, "80")
    svc = await create_service(session, rate="100")
    pricing = PricingService(session, config, fx)
    q = await pricing.quote(svc, 1000)
    assert q.charge == Decimal("1.88") and q.margin == Decimal(50)

    svc.category.margin_percent = Decimal(100)
    await session.flush()
    assert (await pricing.quote(svc, 1000)).charge == Decimal("2.50")
    svc.margin_percent = Decimal(10)
    await session.flush()
    assert (await pricing.quote(svc, 1000)).charge == Decimal("1.38")
    assert await pricing.price_per_1000(svc) == Decimal("1.3750")

    # margin 0 -> charge == cost -> loss guard blocks
    svc.margin_percent = Decimal(0)
    await session.flush()
    with pytest.raises(PricingLossError) as exc:
        await pricing.quote(svc, 1000)
    assert exc.value.quote.charge <= exc.value.quote.cost
    q_nocheck = await pricing.quote(svc, 1000, check_loss=False)
    assert q_nocheck.charge == Decimal("1.25")

    st = SettingsService(session, config)
    await st.set_decimal("min_price_per_1000", Decimal(3))
    await st.set_decimal("min_order_charge", Decimal(5))
    q2 = await pricing.quote(svc, 1000)
    assert q2.price_per_1000 == Decimal("3.0000") and q2.charge == Decimal("5.00")


async def test_pricing_requires_fx(session, config, fx):
    svc = await create_service(session)
    with pytest.raises(FxUnavailableError):
        await PricingService(session, config, fx).quote(svc, 1000)


async def test_fx_manual_mode_and_inr_shop(session, config, http):
    fx = FxService(config, http, sources=[])
    st = SettingsService(session, config)
    await st.set("fx_mode", "manual")
    await st.set_decimal("fx_manual_usd_inr", Decimal(90))
    assert await fx.usd_inr(session) == Decimal(90)
    assert await fx.inr_to_shop(session) == Decimal(1) / Decimal(90)
    assert not await fx.is_stale(session)
    inr_fx = FxService(make_settings(shop_currency="INR"), http, sources=[])
    assert await inr_fx.inr_to_shop(session) == Decimal(1)
    assert await inr_fx.usd_to_shop(session) == Decimal(90)
    assert await fx.usd_to_shop(session) == Decimal(1)


async def test_fx_staleness(session, config, fx):
    st = SettingsService(session, config)
    assert await fx.is_stale(session)
    await st.save_fx_snapshot(FxSnapshot(Decimal(80), utcnow() - timedelta(hours=49), "x"))
    assert await fx.is_stale(session)
    await st.save_fx_snapshot(FxSnapshot(Decimal(80), utcnow(), "x"))
    assert not await fx.is_stale(session)


@respx.mock
async def test_fx_update_with_fallback(session, config, http):
    respx.get(FX_SOURCES[0].url).mock(return_value=httpx.Response(500))
    respx.get(FX_SOURCES[1].url).mock(return_value=httpx.Response(200, text="not json"))
    respx.get(FX_SOURCES[2].url).mock(return_value=httpx.Response(200, json={"usd": {"inr": 83.25}}))
    fx = FxService(config, http)
    snap = await fx.update(session)
    assert snap.usd_inr == Decimal("83.25") and "jsdelivr" in snap.source
    assert await fx.usd_inr(session) == Decimal("83.25")


@respx.mock
async def test_fx_rejects_glitches(session, config, http):
    respx.get(FX_SOURCES[0].url).mock(return_value=httpx.Response(200, json={"result": "success", "rates": {"INR": 5}}))
    respx.get(FX_SOURCES[1].url).mock(return_value=httpx.Response(200, json={"rates": {"INR": 150}}))
    respx.get(FX_SOURCES[2].url).mock(return_value=httpx.Response(200, json={"usd": {}}))
    respx.get(FX_SOURCES[3].url).mock(side_effect=httpx.ConnectError("x"))
    fx = FxService(config, http)
    await SettingsService(session, config).save_fx_snapshot(FxSnapshot(Decimal(83), utcnow(), "x"))
    with pytest.raises(FxUnavailableError):
        await fx.update(session)  # 5 out of range, 150 jumps > 25%
    # first source valid
    respx.get(FX_SOURCES[0].url).mock(
        return_value=httpx.Response(200, json={"result": "success", "rates": {"INR": "84.1"}})
    )
    assert (await fx.update(session)).usd_inr == Decimal("84.1")


@respx.mock
async def test_ton_price_fallback_and_cache(http):
    respx.get(TON_SOURCES[0].url).mock(return_value=httpx.Response(451, text="geo-blocked"))
    okx = respx.get(TON_SOURCES[1].url).mock(
        return_value=httpx.Response(200, json={"code": "0", "data": [{"last": "5.43"}]})
    )
    clock = [100.0]
    svc = CryptoPriceService(http, clock=lambda: clock[0])
    price, source = await svc.ton_usd()
    assert price == Decimal("5.43") and source == "okx"
    await svc.ton_usd()
    assert okx.call_count == 1  # cached
    clock[0] += 61
    await svc.ton_usd()
    assert okx.call_count == 2


@respx.mock
async def test_ton_price_all_fail(http):
    for src in TON_SOURCES:
        respx.get(src.url).mock(return_value=httpx.Response(200, json={}))
    svc = CryptoPriceService(http)
    with pytest.raises(PriceUnavailableError):
        await svc.ton_usd()
    assert await svc.try_ton_usd() is None


@respx.mock
async def test_ton_sources_parsers(http):
    respx.get(TON_SOURCES[2].url).mock(return_value=httpx.Response(200, json={"the-open-network": {"usd": 6.1}}))
    respx.get(TON_SOURCES[3].url).mock(
        return_value=httpx.Response(200, json={"retCode": 0, "result": {"list": [{"lastPrice": "6.2"}]}})
    )
    svc = CryptoPriceService(http, sources=[TON_SOURCES[2]])
    assert (await svc.ton_usd())[0] == Decimal("6.1")
    svc2 = CryptoPriceService(http, sources=[TON_SOURCES[3]])
    assert (await svc2.ton_usd())[0] == Decimal("6.2")


async def test_rate_in_shop(session, config, http):
    await set_fx(session, config, "80")
    fx = FxService(config, http, sources=[])

    async def fake_ton() -> tuple[Decimal, str]:
        return Decimal(5), "fake"

    prices = CryptoPriceService(http, sources=[])
    prices.ton_usd = fake_ton  # type: ignore[method-assign]
    assert await prices.rate_in_shop(session, fx, "USDT") == Decimal(1)
    assert await prices.rate_in_shop(session, fx, "TON") == Decimal(5)
    inr_fx = FxService(make_settings(shop_currency="INR"), http, sources=[])
    assert await prices.rate_in_shop(session, inr_fx, "USDT") == Decimal(80)
    assert await prices.rate_in_shop(session, inr_fx, "TON") == Decimal(400)
    with pytest.raises(PriceUnavailableError):
        await prices.rate_in_shop(session, fx, "DOGE")


async def test_rate_in_shop_without_fx(session, http):
    inr_fx = FxService(make_settings(shop_currency="INR"), http, sources=[])
    with pytest.raises(PriceUnavailableError):
        await CryptoPriceService(http, sources=[]).rate_in_shop(session, inr_fx, "USDT")


def test_price_source_dataclass():
    src = PriceSource("x", "https://x", lambda j: j)
    assert src.name == "x"
