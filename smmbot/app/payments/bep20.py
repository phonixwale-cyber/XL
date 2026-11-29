"""USDT on BNB Smart Chain via JSON-RPC eth_getLogs (no BscScan/Etherscan dependency)."""

from __future__ import annotations

import asyncio
import itertools
import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from app.payments.addresses import evm_address_from_topic, evm_topic_address
from app.payments.base import (
    FetchResult,
    IncomingTransfer,
    MatchMethod,
    NetworkConfigError,
    NetworkError,
    PaymentNetwork,
)

log = logging.getLogger(__name__)

USDT_BEP20 = "0x55d398326f99059fF775485246999027B3197955"
USDT_BEP20_DECIMALS = 18
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
BSC_CHAIN_ID = 56
MAX_RANGES_PER_FETCH = 30


class RpcError(NetworkError):
    pass


class Bep20Network(PaymentNetwork):
    name = "bep20"
    asset = "USDT"
    match_method = MatchMethod.UNIQUE_AMOUNT

    def __init__(
        self,
        address: str,
        rpc_urls: list[str],
        http: httpx.AsyncClient,
        confirmations: int = 15,
        block_range: int = 200,
        contract: str = USDT_BEP20,
        backoff: float = 1.0,
    ) -> None:
        if not rpc_urls:
            raise ValueError("at least one RPC URL is required")
        self._address = address
        self.rpc_urls = rpc_urls
        self.http = http
        self.confirmations = confirmations
        self.block_range = block_range
        self.contract = contract
        self.decimals = USDT_BEP20_DECIMALS
        self.backoff = backoff
        self._current = 0
        self._ids = itertools.count(1)
        self._block_times: dict[int, datetime] = {}

    @property
    def address(self) -> str:
        return self._address

    def is_our_address(self, address: str | None) -> bool:
        return address is not None and address.lower() == self._address.lower()

    async def rpc(self, method: str, params: list[Any]) -> Any:
        """Call JSON-RPC with failover across all URLs (one full round, then backoff)."""
        errors: list[str] = []
        for round_no in range(2):
            for offset in range(len(self.rpc_urls)):
                idx = (self._current + offset) % len(self.rpc_urls)
                url = self.rpc_urls[idx]
                payload = {"jsonrpc": "2.0", "id": next(self._ids), "method": method, "params": params}
                try:
                    resp = await self.http.post(url, json=payload, timeout=20.0)
                    if resp.status_code == 429 or resp.status_code >= 500:
                        errors.append(f"rpc#{idx}: HTTP {resp.status_code}")
                        continue
                    data = resp.json()
                except (httpx.HTTPError, ValueError) as exc:
                    errors.append(f"rpc#{idx}: {type(exc).__name__}")
                    continue
                if not isinstance(data, dict):
                    errors.append(f"rpc#{idx}: bad payload")
                    continue
                if data.get("error"):
                    err = data["error"]
                    message = err.get("message") if isinstance(err, dict) else str(err)
                    errors.append(f"rpc#{idx}: {message}")
                    continue
                self._current = idx
                return data.get("result")
            if round_no == 0:
                await asyncio.sleep(self.backoff)
        raise RpcError("; ".join(errors[-4:]) or "all RPC endpoints failed")

    async def startup_check(self) -> None:
        chain = await self.rpc("eth_chainId", [])
        if int(str(chain), 16) != BSC_CHAIN_ID:
            raise NetworkConfigError(f"BSC_RPC_URLS point to chain {int(str(chain), 16)}, expected 56")
        result = await self.rpc("eth_call", [{"to": self.contract, "data": "0x313ce567"}, "latest"])
        decimals = int(str(result), 16)
        if decimals != USDT_BEP20_DECIMALS:
            raise NetworkConfigError(f"USDT BEP20 decimals() = {decimals}, expected {USDT_BEP20_DECIMALS}")
        self.decimals = decimals

    async def head(self) -> int:
        return int(str(await self.rpc("eth_blockNumber", [])), 16)

    async def block_time(self, number: int) -> datetime:
        if number in self._block_times:
            return self._block_times[number]
        block = await self.rpc("eth_getBlockByNumber", [hex(number), False])
        if not isinstance(block, dict) or "timestamp" not in block:
            raise RpcError(f"block {number} not available")
        ts = datetime.fromtimestamp(int(block["timestamp"], 16), tz=UTC)
        if len(self._block_times) > 2000:
            self._block_times.clear()
        self._block_times[number] = ts
        return ts

    async def _log_to_transfer(self, entry: dict[str, Any]) -> IncomingTransfer | None:
        if entry.get("removed"):
            return None
        topics = entry.get("topics") or []
        if len(topics) < 3 or str(topics[0]).lower() != TRANSFER_TOPIC:
            return None
        if str(entry.get("address", "")).lower() != self.contract.lower():
            return None
        to_addr = evm_address_from_topic(topics[2])
        if not self.is_our_address(to_addr):
            return None
        value = int(entry.get("data") or "0x0", 16)
        if value <= 0:
            return None
        number = int(entry["blockNumber"], 16)
        if entry.get("blockTimestamp"):
            when = datetime.fromtimestamp(int(entry["blockTimestamp"], 16), tz=UTC)
        else:
            when = await self.block_time(number)
        return IncomingTransfer(
            network=self.name,
            tx_id=str(entry["transactionHash"]).lower(),
            sub_index=str(int(entry["logIndex"], 16)),
            to_address=to_addr,
            from_address=evm_address_from_topic(topics[1]),
            token_contract=str(entry["address"]).lower(),
            amount=Decimal(value) / (Decimal(10) ** self.decimals),
            block_time=when,
            raw=entry,
        )

    async def fetch_incoming(self, cursor: str | None) -> FetchResult:
        safe_head = await self.head() - self.confirmations
        last_done = int(cursor) if cursor and cursor.isdigit() else safe_head
        transfers: list[IncomingTransfer] = []
        topic_to = evm_topic_address(self._address)
        for _ in range(MAX_RANGES_PER_FETCH):
            start = last_done + 1
            if start > safe_head:
                break
            end = min(start + self.block_range - 1, safe_head)
            logs = await self.rpc(
                "eth_getLogs",
                [
                    {
                        "fromBlock": hex(start),
                        "toBlock": hex(end),
                        "address": self.contract,
                        "topics": [TRANSFER_TOPIC, None, topic_to],
                    }
                ],
            )
            for entry in logs or []:
                parsed = await self._log_to_transfer(entry)
                if parsed is not None:
                    transfers.append(parsed)
            last_done = end
        return FetchResult(transfers, str(last_done))

    async def lookup_tx(self, tx_hash: str) -> list[IncomingTransfer]:
        tx_hash = tx_hash.strip().lower()
        if not tx_hash.startswith("0x"):
            tx_hash = "0x" + tx_hash
        receipt = await self.rpc("eth_getTransactionReceipt", [tx_hash])
        if not isinstance(receipt, dict) or receipt.get("status") != "0x1":
            return []
        number = int(receipt["blockNumber"], 16)
        if await self.head() - number < self.confirmations:
            return []
        found: list[IncomingTransfer] = []
        for entry in receipt.get("logs") or []:
            topics = entry.get("topics") or []
            if len(topics) < 3 or str(topics[0]).lower() != TRANSFER_TOPIC:
                continue
            if not self.is_our_address(evm_address_from_topic(topics[2])):
                continue
            value = int(entry.get("data") or "0x0", 16)
            found.append(
                IncomingTransfer(
                    network=self.name,
                    tx_id=tx_hash,
                    sub_index=str(int(entry["logIndex"], 16)),
                    to_address=evm_address_from_topic(topics[2]),
                    from_address=evm_address_from_topic(topics[1]),
                    token_contract=str(entry.get("address", "")).lower(),
                    amount=Decimal(value) / (Decimal(10) ** self.decimals),
                    block_time=await self.block_time(number),
                    raw=entry,
                )
            )
        return found
