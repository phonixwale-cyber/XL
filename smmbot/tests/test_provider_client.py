from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
import respx

from app.provider.client import (
    OrderState,
    ProviderApiError,
    ProviderBadResponseError,
    ProviderErrorCode,
    ProviderMaybeSentError,
    ProviderNotConfiguredError,
    ProviderNotSentError,
    SmmFreeClient,
    map_error,
    normalize_status,
    parse_service,
    parse_services,
    parse_status,
)

URL = "https://smmfree.test/api/v2"
FIXTURES = Path(__file__).parent / "fixtures"


async def _no_sleep(_: float) -> None:
    return None


def make_client(http: httpx.AsyncClient, key: str | None = "k123") -> SmmFreeClient:
    return SmmFreeClient(URL, key, http=http, sleep=_no_sleep, read_retries=2)


@respx.mock
async def test_key_sent_in_form_body_not_url(http):
    route = respx.post(URL).mock(return_value=httpx.Response(200, json={"balance": "100.5", "currency": "INR"}))
    bal = await make_client(http).balance()
    assert bal.balance == Decimal("100.5") and bal.currency == "INR"
    req = route.calls.last.request
    assert "k123" not in str(req.url)
    body = parse_qs(req.content.decode())
    assert body["key"] == ["k123"] and body["action"] == ["balance"]
    assert req.headers["content-type"].startswith("application/x-www-form-urlencoded")


@pytest.mark.parametrize(
    ("message", "code"),
    [
        ("Incorrect request", ProviderErrorCode.INCORRECT_REQUEST),
        ("Invalid API key", ProviderErrorCode.INVALID_KEY),
        ("Not enough funds", ProviderErrorCode.NOT_ENOUGH_FUNDS),
        ("Incorrect service ID", ProviderErrorCode.INCORRECT_SERVICE),
        ("Incorrect quantity", ProviderErrorCode.INCORRECT_QUANTITY),
        ("Incorrect link", ProviderErrorCode.INCORRECT_LINK),
        ("Too many requests", ProviderErrorCode.TOO_MANY_REQUESTS),
        ("Incorrect order ID", ProviderErrorCode.INCORRECT_ORDER),
        ("Something odd", ProviderErrorCode.UNKNOWN),
    ],
)
def test_error_mapping(message, code):
    assert map_error(message) == code


@respx.mock
async def test_add_order_success_and_error(http):
    respx.post(URL).mock(return_value=httpx.Response(200, json={"order": 84291}))
    assert await make_client(http).add_order(1, "https://x.com/a", 100) == 84291

    respx.post(URL).mock(return_value=httpx.Response(200, json={"error": "Not enough funds"}))
    with pytest.raises(ProviderApiError) as exc:
        await make_client(http).add_order(1, "https://x.com/a", 100)
    assert exc.value.code == ProviderErrorCode.NOT_ENOUGH_FUNDS


@respx.mock
async def test_add_order_is_never_retried(http):
    route = respx.post(URL).mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(ProviderMaybeSentError):
        await make_client(http).add_order(1, "https://x.com/a", 100)
    assert route.call_count == 1


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (httpx.ConnectError("refused"), ProviderNotSentError),
        (httpx.ConnectTimeout("t"), ProviderNotSentError),
        (httpx.PoolTimeout("t"), ProviderNotSentError),
        (httpx.ProxyError("CONNECT refused"), ProviderNotSentError),
        (httpx.ReadTimeout("t"), ProviderMaybeSentError),
        (httpx.WriteTimeout("t"), ProviderMaybeSentError),
        (httpx.RemoteProtocolError("dropped"), ProviderMaybeSentError),
        (httpx.ReadError("reset"), ProviderMaybeSentError),
    ],
)
@respx.mock
async def test_transport_error_classification(http, exc, expected):
    respx.post(URL).mock(side_effect=exc)
    with pytest.raises(expected):
        await make_client(http).add_order(1, "https://x.com/a", 100)


@respx.mock
async def test_add_order_html_and_5xx_and_missing_id(http):
    respx.post(URL).mock(return_value=httpx.Response(200, text="<html>Cloudflare</html>"))
    with pytest.raises(ProviderBadResponseError):
        await make_client(http).add_order(1, "l", 1)
    respx.post(URL).mock(return_value=httpx.Response(502, text="bad gateway"))
    with pytest.raises(ProviderBadResponseError) as exc:
        await make_client(http).add_order(1, "l", 1)
    assert exc.value.status_code == 502
    respx.post(URL).mock(return_value=httpx.Response(200, json={"ok": True}))
    with pytest.raises(ProviderBadResponseError):
        await make_client(http).add_order(1, "l", 1)
    respx.post(URL).mock(return_value=httpx.Response(404, json={"x": 1}))
    with pytest.raises(ProviderBadResponseError):
        await make_client(http).add_order(1, "l", 1)


@respx.mock
async def test_http_429_maps_to_too_many_requests(http):
    respx.post(URL).mock(return_value=httpx.Response(429, text="slow down"))
    with pytest.raises(ProviderApiError) as exc:
        await make_client(http).add_order(1, "l", 1)
    assert exc.value.code == ProviderErrorCode.TOO_MANY_REQUESTS


@respx.mock
async def test_reads_retry_then_succeed(http):
    route = respx.post(URL).mock(
        side_effect=[
            httpx.Response(200, json={"error": "Too many requests"}),
            httpx.Response(503, text="down"),
            httpx.Response(200, json={"balance": "5", "currency": "INR"}),
        ]
    )
    bal = await make_client(http).balance()
    assert bal.balance == Decimal(5)
    assert route.call_count == 3


@respx.mock
async def test_reads_give_up_and_raise_last(http):
    respx.post(URL).mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(ProviderNotSentError):
        await make_client(http).balance()


@respx.mock
async def test_reads_do_not_retry_hard_errors(http):
    route = respx.post(URL).mock(return_value=httpx.Response(200, json={"error": "Invalid API key"}))
    with pytest.raises(ProviderApiError):
        await make_client(http).balance()
    assert route.call_count == 1


async def test_not_configured(http):
    with pytest.raises(ProviderNotConfiguredError):
        await make_client(http, key=None).balance()
    assert not make_client(http, key=None).configured


@respx.mock
async def test_balance_bad_payloads(http):
    respx.post(URL).mock(return_value=httpx.Response(200, json=[1, 2]))
    with pytest.raises(ProviderBadResponseError):
        await make_client(http).balance()
    respx.post(URL).mock(return_value=httpx.Response(200, json={"currency": "INR"}))
    with pytest.raises(ProviderBadResponseError):
        await make_client(http).balance()


@respx.mock
async def test_services_parsing_from_fixture(http):
    payload = json.loads((FIXTURES / "provider_services_sample.json").read_text())
    respx.post(URL).mock(return_value=httpx.Response(200, json=payload))
    services = await make_client(http).services()
    ids = [s.id for s in services]
    assert 1 in ids and 2 in ids
    first = next(s for s in services if s.id == 1)
    assert first.rate == Decimal("12.5") and first.min == 100 and first.max == 100000
    assert first.refill is True and first.cancel is False
    custom = next(s for s in services if s.id == 3)
    assert custom.type == "Custom Comments"
    # malformed rows are skipped
    assert all(s.id != 999 for s in services)


def test_parse_service_variants():
    assert parse_service({"id": "5", "name": "X", "rate": "1", "min": "10", "max": "100"}).id == 5
    assert parse_service({"service": 5, "name": "", "rate": 1, "min": 1, "max": 2}) is None
    assert parse_service({"service": 5, "name": "a", "rate": -1, "min": 1, "max": 2}) is None
    assert parse_service({"service": 5, "name": "a", "rate": 1, "min": 5, "max": 2}) is None
    assert parse_service("nope") is None
    svc = parse_service(
        {
            "service": 7,
            "name": "a",
            "rate": 1,
            "min": 1,
            "max": 2,
            "refill": "yes",
            "cancel": 0,
            "desc": "d",
            "category": " ",
        }
    )
    assert svc and svc.refill is True and svc.cancel is False and svc.description == "d" and svc.category is None
    svc2 = parse_service({"service": 8, "name": "a", "rate": 1, "min": 1, "max": 2, "refill": "maybe"})
    assert svc2 and svc2.refill is None


def test_parse_services_dict_and_duplicates():
    parsed, skipped = parse_services(
        {
            "a": {"service": 1, "name": "a", "rate": 1, "min": 1, "max": 2},
            "b": {"service": 1, "name": "b", "rate": 1, "min": 1, "max": 2},
        }
    )
    assert len(parsed) == 1 and skipped == 1
    with pytest.raises(ProviderBadResponseError):
        parse_services("text")


@pytest.mark.parametrize(
    ("text", "state"),
    [
        ("Pending", OrderState.PENDING),
        ("processing", OrderState.PROCESSING),
        ("In progress", OrderState.IN_PROGRESS),
        ("IN  PROGRESS", OrderState.IN_PROGRESS),
        ("Completed", OrderState.COMPLETED),
        ("Partial", OrderState.PARTIAL),
        ("Canceled", OrderState.CANCELED),
        ("Cancelled", OrderState.CANCELED),
        ("Refunded?", OrderState.UNKNOWN),
        (None, OrderState.UNKNOWN),
    ],
)
def test_status_normalization(text, state):
    assert normalize_status(text) == state


@respx.mock
async def test_order_status_parsing(http):
    respx.post(URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "charge": "42.50",
                "start_count": "1284",
                "status": "In progress",
                "remains": "310",
                "currency": "INR",
            },
        )
    )
    st = await make_client(http).order_status(84291)
    assert st.state == OrderState.IN_PROGRESS
    assert st.charge == Decimal("42.50") and st.start_count == 1284 and st.remains == 310 and st.currency == "INR"
    blank = parse_status({"status": "Pending", "charge": "", "remains": None, "start_count": ""})
    assert blank.charge is None and blank.remains is None and blank.start_count is None
    with pytest.raises(ProviderBadResponseError):
        parse_status({"foo": 1})
