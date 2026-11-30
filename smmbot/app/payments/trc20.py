"""USDT on TRON via TronGrid (only_confirmed, only_to, contract filter, fingerprint pagination)."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from app.payments.addresses import tron_from_hex, tron_to_hex
from app.payments.base import (
    FetchResult,
    IncomingTransfer,
    MatchMethod,
    NetworkConfigError,
    NetworkError,
    PaymentNetwork,
)
from app.utils.money import to_int

log = logging.getLogger(__name__)

USDT_TRC20 = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
USDT_TRC20_DECIMALS = 6
TRANSFER_TOPIC = "ddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
OVERLAP_MS = 5 * 60 * 1000
MAX_PAGES = 20


class Trc20Network(PaymentNetwork):
    name = "trc20"
    asset = "USDT"
    match_method = MatchMethod.UNIQUE_AMOUNT

    def __init__(
        self,
        address: str,
        api_key: str,
        http: httpx.AsyncClient,
        base_url: str = "https://api.trongrid.io",
        contract: str = USDT_TRC20,
        retries: int = 3,
        backoff: float = 1.0,
    ) -> None:
        self._address = address
        self._api_key = api_key
        self.http = http
        self.base_url = base_url.rstrip("/")
        self.contract = contract
        self.decimals = USDT_TRC20_DECIMALS
        self.retries = retries
        self.backoff = backoff

    @property
    def address(self) -> str:
        return self._address

    def is_our_address(self, address: str | None) -> bool:
        return bool(address) and address == self._address

    async def _request(
        self, method: str, path: str, *, params: dict[str, Any] | None = None, json: dict[str, Any] | None = None
    ) -> Any:
        url = f"{self.base_url}{path}"
        headers = {"TRON-PRO-API-KEY": self._api_key, "Accept": "application/json"}
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                resp = await self.http.request(method, url, params=params, json=json, headers=headers, timeout=20.0)
            except httpx.HTTPError as exc:
                last = NetworkError(f"TronGrid {type(exc).__name__}")
            else:
                if resp.status_code == 429 or resp.status_code >= 500:
                    last = NetworkError(f"TronGrid HTTP {resp.status_code}")
                elif resp.status_code >= 400:
                    raise NetworkError(f"TronGrid HTTP {resp.status_code}")
                else:
                    try:
                        return resp.json()
                    except ValueError as exc:
                        raise NetworkError("TronGrid returned non-JSON") from exc
            if attempt < self.retries:
                await asyncio.sleep(self.backoff * (2**attempt))
        assert last is not None
        raise last

    async def startup_check(self) -> None:
        data = await self._request(
            "POST",
            "/wallet/triggerconstantcontract",
            json={
                "owner_address": self._address,
                "contract_address": self.contract,
                "function_selector": "decimals()",
                "visible": True,
            },
        )
        results = data.get("constant_result") if isinstance(data, dict) else None
        if not results:
            raise NetworkError("TronGrid: decimals() returned no result")
        decimals = int(results[0], 16)
        if decimals != USDT_TRC20_DECIMALS:
            raise NetworkConfigError(f"USDT TRC20 decimals() = {decimals}, expected {USDT_TRC20_DECIMALS}")
        self.decimals = decimals

    def _parse_row(self, row: dict[str, Any]) -> IncomingTransfer | None:
        token = row.get("token_info") or {}
        if token.get("address") != self.contract:  # re-check the contract on every row
            return None
        if row.get("type") not in (None, "Transfer"):
            return None
        if row.get("to") != self._address:
            return None
        raw_value = to_int(row.get("value"))
        ts = to_int(row.get("block_timestamp"))
        tx = row.get("transaction_id")
        if raw_value is None or ts is None or not tx or raw_value <= 0:
            return None
        sender = str(row.get("from") or "")
        return IncomingTransfer(
            network=self.name,
            tx_id=str(tx),
            sub_index=f"{sender}:{raw_value}",
            to_address=self._address,
            from_address=sender or None,
            token_contract=self.contract,
            amount=Decimal(raw_value) / (Decimal(10) ** self.decimals),
            block_time=datetime.fromtimestamp(ts / 1000, tz=UTC),
            raw=row,
        )

    async def fetch_incoming(self, cursor: str | None) -> FetchResult:
        now_ms = int(datetime.now(UTC).timestamp() * 1000)
        start = int(cursor) if cursor and cursor.isdigit() else now_ms - 10 * 60 * 1000
        params: dict[str, Any] = {
            "only_to": "true",
            "only_confirmed": "true",
            "contract_address": self.contract,
            "limit": 200,
            "min_timestamp": max(start - OVERLAP_MS, 0),
            "order_by": "block_timestamp,asc",
        }
        transfers: list[IncomingTransfer] = []
        max_ts = start
        for _ in range(MAX_PAGES):
            data = await self._request("GET", f"/v1/accounts/{self._address}/transactions/trc20", params=params)
            if not isinstance(data, dict) or data.get("success") is False:
                raise NetworkError("TronGrid: unexpected response")
            for row in data.get("data") or []:
                if not isinstance(row, dict):
                    continue
                ts = to_int(row.get("block_timestamp"))
                if ts is not None:
                    max_ts = max(max_ts, ts)
                parsed = self._parse_row(row)
                if parsed is not None:
                    transfers.append(parsed)
            fingerprint = (data.get("meta") or {}).get("fingerprint")
            if not fingerprint:
                break
            params = {**params, "fingerprint": fingerprint}
        return FetchResult(transfers, str(max_ts))

    async def lookup_tx(self, tx_hash: str) -> list[IncomingTransfer]:
        tx_hash = tx_hash.strip().lower().removeprefix("0x")
        info = await self._request("POST", "/walletsolidity/gettransactioninfobyid", json={"value": tx_hash})
        if not isinstance(info, dict) or not info.get("id"):
            return []  # unknown or not yet confirmed (solidified)
        if (info.get("receipt") or {}).get("result") not in (None, "SUCCESS"):
            return []
        ts = to_int(info.get("blockTimeStamp")) or 0
        our_hex = tron_to_hex(self._address)[2:]
        contract_hex = tron_to_hex(self.contract)[2:]
        found: list[IncomingTransfer] = []
        for log_entry in info.get("log") or []:
            topics = log_entry.get("topics") or []
            if len(topics) < 3 or topics[0].lower() != TRANSFER_TOPIC:
                continue
            log_contract = str(log_entry.get("address", "")).lower()[-40:]
            to_hex = topics[2].lower()[-40:]
            if to_hex != our_hex:
                continue
            value = int(log_entry.get("data") or "0", 16)
            sender = tron_from_hex(topics[1][-40:])
            found.append(
                IncomingTransfer(
                    network=self.name,
                    tx_id=tx_hash,
                    sub_index=f"{sender}:{value}",
                    to_address=self._address,
                    from_address=sender,
                    token_contract=tron_from_hex(log_contract) if log_contract != contract_hex else self.contract,
                    amount=Decimal(value) / (Decimal(10) ** self.decimals),
                    block_time=datetime.fromtimestamp(ts / 1000, tz=UTC),
                    raw={"log": log_entry, "blockTimeStamp": ts},
                )
            )
        return found
