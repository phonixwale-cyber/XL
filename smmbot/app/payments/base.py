"""Payment network interface. New networks/gateways implement ``PaymentNetwork``."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from app.db.models import Invoice

NETWORK_LABELS = {"trc20": "USDT · TRC20 (Tron)", "bep20": "USDT · BEP20 (BNB Chain)", "ton": "TON"}
NETWORK_ASSETS = {"trc20": "USDT", "bep20": "USDT", "ton": "TON"}


class MatchMethod(StrEnum):
    UNIQUE_AMOUNT = "amount"
    COMMENT = "comment"


class NetworkError(Exception):
    """A watcher/explorer request failed (retryable)."""


class NetworkConfigError(Exception):
    """The network must not be enabled (e.g. token decimals mismatch)."""


@dataclass(slots=True)
class IncomingTransfer:
    network: str
    tx_id: str
    sub_index: str
    to_address: str
    amount: Decimal
    block_time: datetime
    from_address: str | None = None
    token_contract: str | None = None
    comment: str | None = None
    confirmed: bool = True
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class FetchResult:
    transfers: list[IncomingTransfer]
    cursor: str | None


class PaymentNetwork(ABC):
    name: str
    asset: str
    match_method: MatchMethod
    amount_places: int = 2  # decimals used for invoice amounts
    contract: str = ""  # token contract for token networks; empty for native coins

    @property
    def label(self) -> str:
        return NETWORK_LABELS.get(self.name, self.name)

    @property
    @abstractmethod
    def address(self) -> str:
        """Our public receiving address (from .env, never editable in Telegram)."""

    @abstractmethod
    async def startup_check(self) -> None:
        """Verify connectivity/contract; raise NetworkConfigError to keep the network disabled."""

    @abstractmethod
    async def fetch_incoming(self, cursor: str | None) -> FetchResult:
        """Return confirmed incoming transfers newer than ``cursor`` and the new cursor."""

    @abstractmethod
    async def lookup_tx(self, tx_hash: str) -> list[IncomingTransfer]:
        """Find confirmed incoming transfers to our address inside a transaction (for manual checks)."""

    @abstractmethod
    def is_our_address(self, address: str | None) -> bool:
        """Compare with our address using the network's normalization rules."""

    def qr_payload(self, invoice: Invoice) -> str:
        return invoice.address

    def pay_url(self, invoice: Invoice) -> str | None:
        return None

    @staticmethod
    def looks_like_tx_hash(value: str) -> bool:
        return 40 <= len(value) <= 100 and all(ch.isalnum() or ch in "+/=_-" for ch in value)
