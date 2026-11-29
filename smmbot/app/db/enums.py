from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    USER = "user"
    SUPPORT = "support"
    ADMIN = "admin"
    OWNER = "owner"

    @property
    def level(self) -> int:
        return _ROLE_LEVEL[self]

    def at_least(self, other: Role) -> bool:
        return self.level >= other.level


_ROLE_LEVEL = {Role.USER: 0, Role.SUPPORT: 1, Role.ADMIN: 2, Role.OWNER: 3}


class LedgerType(StrEnum):
    DEPOSIT = "deposit"
    ORDER_CHARGE = "order_charge"
    REFUND = "refund"
    PARTIAL_REFUND = "partial_refund"
    ADMIN_CREDIT = "admin_credit"
    ADMIN_DEBIT = "admin_debit"
    REFERRAL_BONUS = "referral_bonus"


class OrderStatus(StrEnum):
    QUEUED = "queued"
    SUBMITTING = "submitting"
    PROCESSING = "processing"
    COMPLETED = "completed"
    PARTIAL = "partial"
    CANCELED = "canceled"
    FAILED = "failed"
    UNCERTAIN = "uncertain"

    @property
    def is_terminal(self) -> bool:
        return self in (OrderStatus.COMPLETED, OrderStatus.PARTIAL, OrderStatus.CANCELED, OrderStatus.FAILED)


class InvoiceStatus(StrEnum):
    PENDING = "pending"
    PAID = "paid"
    EXPIRED = "expired"
    CANCELED = "canceled"


class TransferStatus(StrEnum):
    MATCHED = "matched"
    UNMATCHED = "unmatched"
    IGNORED = "ignored"
    MANUALLY_CREDITED = "manually_credited"


class Network(StrEnum):
    TRC20 = "trc20"
    BEP20 = "bep20"
    TON = "ton"


class TicketStatus(StrEnum):
    OPEN = "open"
    CLOSED = "closed"


class TicketCategory(StrEnum):
    ORDER = "order"
    PAYMENT = "payment"
    REFILL = "refill"
    CANCEL = "cancel"
    OTHER = "other"


class BroadcastStatus(StrEnum):
    RUNNING = "running"
    DONE = "done"
    CANCELED = "canceled"


class DisabledReason(StrEnum):
    MANUAL = "manual"
    PROVIDER_REMOVED = "provider_removed"
    UNSUPPORTED_TYPE = "unsupported_type"
    INVALID_SERVICE = "invalid_service"
