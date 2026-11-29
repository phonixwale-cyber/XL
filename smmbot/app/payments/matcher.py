"""Pure matching rules (no I/O) for unique-amount (USDT) and comment (TON) invoices."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from app.db.enums import InvoiceStatus
from app.payments.base import IncomingTransfer
from app.utils.money import round_down


class MatchReason(StrEnum):
    OK = "ok"
    WRONG_ADDRESS = "wrong_address"
    WRONG_TOKEN = "wrong_token"  # noqa: S105 - not a secret
    UNCONFIRMED = "unconfirmed"
    NO_MATCHING_AMOUNT = "no_matching_amount"
    OUTSIDE_WINDOW = "outside_window"
    ALREADY_PAID = "already_paid"
    MISSING_COMMENT = "missing_comment"
    UNKNOWN_COMMENT = "unknown_comment"
    RATE_UNAVAILABLE = "rate_unavailable"


REASON_TEXT = {
    MatchReason.WRONG_ADDRESS: "not sent to our address",
    MatchReason.WRONG_TOKEN: "wrong token contract",
    MatchReason.UNCONFIRMED: "not confirmed yet",
    MatchReason.NO_MATCHING_AMOUNT: "amount doesn't match any invoice",
    MatchReason.OUTSIDE_WINDOW: "arrived outside the invoice window",
    MatchReason.ALREADY_PAID: "invoice already paid",
    MatchReason.MISSING_COMMENT: "no comment / memo",
    MatchReason.UNKNOWN_COMMENT: "comment doesn't match any invoice",
    MatchReason.RATE_UNAVAILABLE: "TON price unavailable at credit time",
}


@dataclass(frozen=True, slots=True)
class InvoiceCandidate:
    id: int
    user_id: int
    amount: Decimal
    status: InvoiceStatus
    created_at: datetime
    expires_at: datetime
    reserved_until: datetime
    rate: Decimal
    comment: str | None = None


def normalize_comment(comment: str | None) -> str:
    return (comment or "").strip().upper()


def match_unique_amount(
    transfer: IncomingTransfer,
    candidates: list[InvoiceCandidate],
    *,
    to_our_address: bool,
    expected_contract: str,
) -> tuple[InvoiceCandidate | None, MatchReason]:
    if not to_our_address:
        return None, MatchReason.WRONG_ADDRESS
    if (transfer.token_contract or "").lower() != expected_contract.lower():
        return None, MatchReason.WRONG_TOKEN
    if not transfer.confirmed:
        return None, MatchReason.UNCONFIRMED
    same_amount = [c for c in candidates if c.amount == transfer.amount]
    if not same_amount:
        return None, MatchReason.NO_MATCHING_AMOUNT
    unpaid = [c for c in same_amount if c.status != InvoiceStatus.PAID]
    if not unpaid:
        return None, MatchReason.ALREADY_PAID
    in_window = [c for c in unpaid if c.created_at <= transfer.block_time <= c.reserved_until]
    if not in_window:
        return None, MatchReason.OUTSIDE_WINDOW
    return max(in_window, key=lambda c: c.created_at), MatchReason.OK


def match_comment(
    transfer: IncomingTransfer,
    invoice: InvoiceCandidate | None,
    *,
    to_our_address: bool,
) -> tuple[InvoiceCandidate | None, MatchReason]:
    if not to_our_address:
        return None, MatchReason.WRONG_ADDRESS
    if not transfer.confirmed:
        return None, MatchReason.UNCONFIRMED
    if not normalize_comment(transfer.comment):
        return None, MatchReason.MISSING_COMMENT
    if invoice is None:
        return None, MatchReason.UNKNOWN_COMMENT
    if invoice.status == InvoiceStatus.PAID:
        return None, MatchReason.ALREADY_PAID
    if transfer.block_time < invoice.created_at:
        return None, MatchReason.OUTSIDE_WINDOW
    return invoice, MatchReason.OK


def comment_credit_rate(invoice: InvoiceCandidate, paid_at: datetime, current_rate: Decimal | None) -> Decimal | None:
    """Locked rate if paid in time; after expiry the lower of the locked and current rates."""
    if paid_at <= invoice.expires_at:
        return invoice.rate
    if current_rate is None:
        return None
    return min(invoice.rate, current_rate)


def credit_value(amount: Decimal, rate: Decimal) -> Decimal:
    return round_down(amount * rate)
