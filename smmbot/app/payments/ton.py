"""Native TON via toncenter v2: incoming transactions with text comments (invoice code)."""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import time
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import quote

import httpx

from app.db.models import Invoice
from app.payments.addresses import ton_hash_bytes, ton_same_address
from app.payments.base import FetchResult, IncomingTransfer, MatchMethod, NetworkError, PaymentNetwork

log = logging.getLogger(__name__)

NANO = Decimal(10) ** 9
PAGE_LIMIT = 50
MAX_PAGES = 10
FIRST_RUN_LOOKBACK = 600  # seconds


def nano_to_ton(value: Any) -> Decimal:
    return Decimal(int(value)) / NANO


def ton_to_nano(value: Decimal) -> int:
    return int((value * NANO).to_integral_value())


def decode_comment(in_msg: dict[str, Any]) -> str | None:
    """toncenter v2 gives ``message`` (decoded) and ``msg_data.text`` (base64)."""
    msg_data = in_msg.get("msg_data") or {}
    if msg_data.get("@type") == "msg.dataText" and msg_data.get("text"):
        try:
            text = base64.b64decode(msg_data["text"]).decode("utf-8", errors="replace")
            return text.strip() or None
        except (binascii.Error, ValueError):
            pass
    message = in_msg.get("message")
    if isinstance(message, str) and message.strip():
        return message.strip()
    return None


class TonNetwork(PaymentNetwork):
    name = "ton"
    asset = "TON"
    match_method = MatchMethod.COMMENT

    def __init__(
        self,
        address: str,
        http: httpx.AsyncClient,
        api_key: str | None = None,
        base_url: str = "https://toncenter.com/api/v2",
        retries: int = 3,
        backoff: float = 1.0,
    ) -> None:
        self._address = address
        self.http = http
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.retries = retries
        self.backoff = backoff
        # Without a key toncenter allows ~1 request per second.
        self.min_interval = 0.15 if api_key else 1.1
        self._last_call = 0.0
        self._lock = asyncio.Lock()

    @property
    def address(self) -> str:
        return self._address

    def is_our_address(self, address: str | None) -> bool:
        return ton_same_address(address, self._address)

    async def _get(self, method: str, params: dict[str, Any]) -> Any:
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers["X-API-Key"] = self.api_key
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            async with self._lock:
                wait = self.min_interval - (time.monotonic() - self._last_call)
                if wait > 0:
                    await asyncio.sleep(wait)
                self._last_call = time.monotonic()
                try:
                    resp = await self.http.get(
                        f"{self.base_url}/{method}", params=params, headers=headers, timeout=20.0
                    )
                except httpx.HTTPError as exc:
                    resp = None
                    last = NetworkError(f"toncenter {type(exc).__name__}")
            if resp is not None:
                if resp.status_code == 429 or resp.status_code >= 500:
                    last = NetworkError(f"toncenter HTTP {resp.status_code}")
                else:
                    try:
                        data = resp.json()
                    except ValueError as exc:
                        raise NetworkError("toncenter returned non-JSON") from exc
                    if not isinstance(data, dict) or not data.get("ok"):
                        raise NetworkError(
                            f"toncenter error: {str(data.get('error') if isinstance(data, dict) else data)[:100]}"
                        )
                    return data.get("result")
            if attempt < self.retries:
                await asyncio.sleep(self.backoff * (2**attempt))
        assert last is not None
        raise last

    async def startup_check(self) -> None:
        await self._get("getAddressBalance", {"address": self._address})

    def parse_tx(self, tx: dict[str, Any]) -> IncomingTransfer | None:
        in_msg = tx.get("in_msg") or {}
        source = in_msg.get("source")
        if not source:  # external message = our own outgoing transaction
            return None
        if in_msg.get("bounced") is True:
            return None
        if not self.is_our_address(in_msg.get("destination")):
            return None
        try:
            value = int(in_msg.get("value") or 0)
        except (TypeError, ValueError):
            return None
        if value <= 0:
            return None
        tx_id = tx.get("transaction_id") or {}
        lt, tx_hash = str(tx_id.get("lt", "")), str(tx_id.get("hash", ""))
        if not lt or not tx_hash:
            return None
        return IncomingTransfer(
            network=self.name,
            tx_id=tx_hash,
            sub_index=lt,
            to_address=self._address,
            from_address=str(source),
            token_contract=None,
            amount=Decimal(value) / NANO,
            block_time=datetime.fromtimestamp(int(tx.get("utime") or 0), tz=UTC),
            comment=decode_comment(in_msg),
            raw=tx,
        )

    async def _page(
        self, lt: str | None = None, tx_hash: str | None = None, to_lt: str | None = None
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"address": self._address, "limit": PAGE_LIMIT, "archival": "true"}
        if lt and tx_hash:
            params["lt"] = lt
            params["hash"] = tx_hash
        if to_lt:
            params["to_lt"] = to_lt
        result = await self._get("getTransactions", params)
        return [r for r in (result or []) if isinstance(r, dict)]

    async def fetch_incoming(self, cursor: str | None) -> FetchResult:
        """Walk back from the newest transaction to ``cursor`` (an lt), newest first."""
        if cursor is None:
            # First run: start from "now", keeping only the last few minutes of history.
            latest = await self._page()
            newest = max((int((t.get("transaction_id") or {}).get("lt", 0)) for t in latest), default=0)
            horizon = time.time() - FIRST_RUN_LOOKBACK
            recent = [p for t in latest if (p := self.parse_tx(t)) and p.block_time.timestamp() >= horizon]
            return FetchResult(recent, str(newest))
        cursor_lt = int(cursor)
        transfers: list[IncomingTransfer] = []
        seen: set[str] = set()
        newest_lt = cursor_lt
        page_lt: str | None = None
        page_hash: str | None = None
        for _ in range(MAX_PAGES):
            rows = await self._page(page_lt, page_hash, to_lt=str(cursor_lt))
            fresh = 0
            for tx in rows:
                tid = tx.get("transaction_id") or {}
                lt = int(tid.get("lt", 0))
                key = f"{lt}:{tid.get('hash')}"
                if lt <= cursor_lt or key in seen:
                    continue
                seen.add(key)
                fresh += 1
                newest_lt = max(newest_lt, lt)
                parsed = self.parse_tx(tx)
                if parsed is not None:
                    transfers.append(parsed)
            if len(rows) < PAGE_LIMIT or fresh == 0:
                break
            last = rows[-1].get("transaction_id") or {}
            page_lt, page_hash = str(last.get("lt")), str(last.get("hash"))
        return FetchResult(transfers, str(newest_lt))

    async def lookup_tx(self, tx_hash: str) -> list[IncomingTransfer]:
        wanted = ton_hash_bytes(tx_hash)
        if wanted is None:
            return []
        page_lt: str | None = None
        page_hash: str | None = None
        for _ in range(MAX_PAGES):
            rows = await self._page(page_lt, page_hash)
            for tx in rows:
                tid = tx.get("transaction_id") or {}
                if ton_hash_bytes(str(tid.get("hash", ""))) == wanted:
                    parsed = self.parse_tx(tx)
                    return [parsed] if parsed else []
            if len(rows) < PAGE_LIMIT:
                break
            last = rows[-1].get("transaction_id") or {}
            page_lt, page_hash = str(last.get("lt")), str(last.get("hash"))
        return []

    def qr_payload(self, invoice: Invoice) -> str:
        return (
            f"ton://transfer/{invoice.address}?amount={ton_to_nano(invoice.amount)}&text={quote(invoice.comment or '')}"
        )

    def pay_url(self, invoice: Invoice) -> str | None:
        # Telegram buttons accept only http(s)/tg:// URLs, so use Tonkeeper's universal https link.
        return (
            f"https://app.tonkeeper.com/transfer/{invoice.address}?amount={ton_to_nano(invoice.amount)}"
            f"&text={quote(invoice.comment or '')}"
        )
