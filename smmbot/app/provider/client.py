"""Async client for the smmfree.com API (POST form-encoded, key in the body).

Errors come back as HTTP 200 with an ``error`` field. Transport failures are split into
"the request never left" (safe to retry) and "the request may have been sent" (NOT safe to
retry an order: the API has no idempotency key).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Any

import httpx

from app.utils.money import to_decimal, to_int

log = logging.getLogger(__name__)


class ProviderErrorCode(StrEnum):
    INCORRECT_REQUEST = "incorrect_request"
    INVALID_KEY = "invalid_key"
    NOT_ENOUGH_FUNDS = "not_enough_funds"
    INCORRECT_SERVICE = "incorrect_service"
    INCORRECT_QUANTITY = "incorrect_quantity"
    INCORRECT_LINK = "incorrect_link"
    TOO_MANY_REQUESTS = "too_many_requests"
    INCORRECT_ORDER = "incorrect_order"
    UNKNOWN = "unknown"


_ERROR_PATTERNS: list[tuple[str, ProviderErrorCode]] = [
    ("invalid api key", ProviderErrorCode.INVALID_KEY),
    ("api key", ProviderErrorCode.INVALID_KEY),
    ("not enough funds", ProviderErrorCode.NOT_ENOUGH_FUNDS),
    ("insufficient", ProviderErrorCode.NOT_ENOUGH_FUNDS),
    ("incorrect service", ProviderErrorCode.INCORRECT_SERVICE),
    ("incorrect quantity", ProviderErrorCode.INCORRECT_QUANTITY),
    ("quantity", ProviderErrorCode.INCORRECT_QUANTITY),
    ("incorrect link", ProviderErrorCode.INCORRECT_LINK),
    ("too many requests", ProviderErrorCode.TOO_MANY_REQUESTS),
    ("incorrect order", ProviderErrorCode.INCORRECT_ORDER),
    ("incorrect request", ProviderErrorCode.INCORRECT_REQUEST),
]


def map_error(message: str) -> ProviderErrorCode:
    low = message.strip().lower()
    for pattern, code in _ERROR_PATTERNS:
        if pattern in low:
            return code
    return ProviderErrorCode.UNKNOWN


class ProviderError(Exception):
    """Base class for all provider failures."""


class ProviderNotConfiguredError(ProviderError):
    pass


class ProviderApiError(ProviderError):
    """The provider answered with an ``error`` field (or HTTP 429)."""

    def __init__(self, message: str, code: ProviderErrorCode | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code or map_error(message)


class ProviderTransportError(ProviderError):
    pass


class ProviderNotSentError(ProviderTransportError):
    """The request never reached the provider (connect error / connect timeout)."""


class ProviderMaybeSentError(ProviderTransportError):
    """The request may have been processed (read/write timeout, dropped connection)."""


class ProviderBadResponseError(ProviderError):
    """5xx, non-JSON or HTML body. For ``add`` this is treated as maybe-sent."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class OrderState(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    PARTIAL = "partial"
    CANCELED = "canceled"
    UNKNOWN = "unknown"


_STATUS_MAP = {
    "pending": OrderState.PENDING,
    "processing": OrderState.PROCESSING,
    "in progress": OrderState.IN_PROGRESS,
    "inprogress": OrderState.IN_PROGRESS,
    "in_progress": OrderState.IN_PROGRESS,
    "completed": OrderState.COMPLETED,
    "complete": OrderState.COMPLETED,
    "partial": OrderState.PARTIAL,
    "canceled": OrderState.CANCELED,
    "cancelled": OrderState.CANCELED,
}


def normalize_status(value: Any) -> OrderState:
    if value is None:
        return OrderState.UNKNOWN
    key = " ".join(str(value).strip().lower().split())
    return _STATUS_MAP.get(key, OrderState.UNKNOWN)


def _to_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    if isinstance(value, int | float):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "y", "on"}:
        return True
    if text in {"0", "false", "no", "n", "off"}:
        return False
    return None


def _clean_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


@dataclass(slots=True)
class ProviderServiceInfo:
    id: int
    name: str
    rate: Decimal
    min: int
    max: int
    type: str | None = None
    category: str | None = None
    refill: bool | None = None
    cancel: bool | None = None
    description: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ProviderBalance:
    balance: Decimal
    currency: str | None


@dataclass(slots=True)
class ProviderOrderStatus:
    status_text: str
    state: OrderState
    charge: Decimal | None
    start_count: int | None
    remains: int | None
    currency: str | None
    raw: dict[str, Any] = field(default_factory=dict)


def parse_service(item: Any) -> ProviderServiceInfo | None:
    """Parse one service row defensively. Only id/name/rate/min/max are required."""
    if not isinstance(item, dict):
        return None
    sid = to_int(item.get("service", item.get("id")))
    name = _clean_str(item.get("name"))
    rate = to_decimal(item.get("rate"))
    min_qty = to_int(item.get("min"))
    max_qty = to_int(item.get("max"))
    if sid is None or name is None or rate is None or min_qty is None or max_qty is None:
        return None
    if rate < 0 or min_qty <= 0 or max_qty < min_qty:
        return None
    return ProviderServiceInfo(
        id=sid,
        name=name[:1000],
        rate=rate,
        min=min_qty,
        max=max_qty,
        type=_clean_str(item.get("type")),
        category=_clean_str(item.get("category")),
        refill=_to_bool(item.get("refill")),
        cancel=_to_bool(item.get("cancel")),
        description=_clean_str(item.get("description", item.get("desc"))),
        raw=item,
    )


def parse_services(payload: Any) -> tuple[list[ProviderServiceInfo], int]:
    """Return (parsed services, number of rows skipped)."""
    rows: list[Any]
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        rows = [v for v in payload.values() if isinstance(v, dict)]
    else:
        raise ProviderBadResponseError("services: unexpected payload type")
    parsed: list[ProviderServiceInfo] = []
    skipped = 0
    seen: set[int] = set()
    for row in rows:
        svc = parse_service(row)
        if svc is None or svc.id in seen:
            skipped += 1
            continue
        seen.add(svc.id)
        parsed.append(svc)
    return parsed, skipped


def parse_status(payload: Any) -> ProviderOrderStatus:
    if not isinstance(payload, dict) or "status" not in payload:
        raise ProviderBadResponseError("status: unexpected payload")
    text = str(payload.get("status") or "").strip()
    return ProviderOrderStatus(
        status_text=text,
        state=normalize_status(text),
        charge=to_decimal(payload.get("charge")),
        start_count=to_int(payload.get("start_count")),
        remains=to_int(payload.get("remains")),
        currency=_clean_str(payload.get("currency")),
        raw=payload,
    )


Sleep = Callable[[float], Awaitable[None]]


class SmmFreeClient:
    def __init__(
        self,
        api_url: str,
        api_key: str | None,
        *,
        http: httpx.AsyncClient | None = None,
        timeout: float = 30.0,
        read_retries: int = 3,
        retry_base_delay: float = 2.0,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self.api_url = api_url
        self._key = api_key
        self._own_http = http is None
        self._http = http or httpx.AsyncClient()
        self._timeout = httpx.Timeout(timeout, connect=10.0)
        self._read_retries = read_retries
        self._retry_base_delay = retry_base_delay
        self._sleep = sleep
        self._submit_lock = asyncio.Lock()

    @property
    def configured(self) -> bool:
        return bool(self._key)

    async def aclose(self) -> None:
        if self._own_http:
            await self._http.aclose()

    async def _post_once(self, data: dict[str, Any]) -> Any:
        if not self._key:
            raise ProviderNotConfiguredError("SMMFREE_API_KEY is not set")
        form = {**{k: str(v) for k, v in data.items()}, "key": self._key}
        try:
            resp = await self._http.post(self.api_url, data=form, timeout=self._timeout)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ProxyError) as exc:
            # The request never reached smmfree (proxy CONNECT refusals happen before sending too).
            raise ProviderNotSentError(f"{type(exc).__name__}: connection not established") from exc
        except httpx.UnsupportedProtocol as exc:
            raise ProviderNotSentError("unsupported protocol in SMMFREE_API_URL") from exc
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
            raise ProviderMaybeSentError(f"{type(exc).__name__}: response not received") from exc
        except httpx.HTTPError as exc:
            raise ProviderMaybeSentError(f"{type(exc).__name__}") from exc
        if resp.status_code == 429:
            raise ProviderApiError("Too many requests", ProviderErrorCode.TOO_MANY_REQUESTS)
        if resp.status_code >= 500:
            raise ProviderBadResponseError(f"HTTP {resp.status_code}", resp.status_code)
        try:
            payload = resp.json()
        except ValueError as exc:
            snippet = resp.text[:80].replace("\n", " ")
            raise ProviderBadResponseError(f"non-JSON response (HTTP {resp.status_code}): {snippet}") from exc
        if isinstance(payload, dict) and payload.get("error"):
            raise ProviderApiError(str(payload["error"]))
        if resp.status_code >= 400:
            raise ProviderBadResponseError(f"HTTP {resp.status_code}", resp.status_code)
        return payload

    async def _read(self, data: dict[str, Any]) -> Any:
        """Safe read with automatic retries on transient failures."""
        last: ProviderError | None = None
        for attempt in range(self._read_retries + 1):
            try:
                return await self._post_once(data)
            except ProviderApiError as exc:
                if exc.code != ProviderErrorCode.TOO_MANY_REQUESTS:
                    raise
                last = exc
            except (ProviderTransportError, ProviderBadResponseError) as exc:
                last = exc
            if attempt < self._read_retries:
                await self._sleep(self._retry_base_delay * (2**attempt))
        assert last is not None
        raise last

    async def balance(self) -> ProviderBalance:
        payload = await self._read({"action": "balance"})
        if not isinstance(payload, dict):
            raise ProviderBadResponseError("balance: unexpected payload")
        value = to_decimal(payload.get("balance"))
        if value is None:
            raise ProviderBadResponseError("balance: missing balance field")
        return ProviderBalance(balance=value, currency=_clean_str(payload.get("currency")))

    async def services_raw(self) -> Any:
        return await self._read({"action": "services"})

    async def services(self) -> list[ProviderServiceInfo]:
        payload = await self.services_raw()
        parsed, skipped = parse_services(payload)
        if skipped:
            log.warning("Provider services: skipped %d malformed rows", skipped)
        return parsed

    async def order_status(self, provider_order_id: int) -> ProviderOrderStatus:
        payload = await self._read({"action": "status", "order": provider_order_id})
        return parse_status(payload)

    async def add_order(self, service_id: int, link: str, quantity: int) -> int:
        """Place an order. Never retried automatically; orders are submitted one at a time."""
        async with self._submit_lock:
            payload = await self._post_once(
                {"action": "add", "service": service_id, "link": link, "quantity": quantity}
            )
        order_id = to_int(payload.get("order")) if isinstance(payload, dict) else None
        if order_id is None:
            raise ProviderBadResponseError("add: response has no order id")
        return order_id
