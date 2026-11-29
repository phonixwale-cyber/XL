"""SQLAlchemy ORM models. Money columns use NUMERIC(18,6); crypto amounts NUMERIC(38,18)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

import sqlalchemy as sa
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.db.enums import (
    BroadcastStatus,
    DisabledReason,
    InvoiceStatus,
    LedgerType,
    OrderStatus,
    Role,
    TicketCategory,
    TicketStatus,
    TransferStatus,
)

MONEY = Numeric(18, 6)
CRYPTO = Numeric(38, 18)
RATE = Numeric(24, 12)

NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def str_enum(enum_cls: type[StrEnum], length: int = 24) -> sa.Enum:
    return sa.Enum(
        enum_cls,
        native_enum=False,
        length=length,
        values_callable=lambda e: [m.value for m in e],
        validate_strings=True,
        create_constraint=False,
    )


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


def _now_col() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class User(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("balance >= 0", name="balance_non_negative"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tg_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    username: Mapped[str | None] = mapped_column(String(64), index=True)
    first_name: Mapped[str | None] = mapped_column(String(128))
    last_name: Mapped[str | None] = mapped_column(String(128))
    language: Mapped[str] = mapped_column(String(8), default="en", server_default="en")
    balance: Mapped[Decimal] = mapped_column(MONEY, default=Decimal(0), server_default="0")
    total_deposited: Mapped[Decimal] = mapped_column(MONEY, default=Decimal(0), server_default="0")
    total_spent: Mapped[Decimal] = mapped_column(MONEY, default=Decimal(0), server_default="0")
    role: Mapped[Role] = mapped_column(str_enum(Role), default=Role.USER, server_default=Role.USER.value)
    is_banned: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa.false())
    ban_reason: Mapped[str | None] = mapped_column(String(500))
    bot_blocked: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa.false())
    referrer_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    staff_notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now_col()
    last_seen_at: Mapped[datetime] = _now_col()

    @property
    def display_name(self) -> str:
        full = " ".join(p for p in (self.first_name, self.last_name) if p)
        return full or (f"@{self.username}" if self.username else str(self.tg_id))


class BalanceLedger(Base):
    __tablename__ = "balance_ledger"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    balance_after: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    type: Mapped[LedgerType] = mapped_column(str_enum(LedgerType), nullable=False, index=True)
    reference: Mapped[str | None] = mapped_column(String(64))
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    comment: Mapped[str | None] = mapped_column(String(500))
    idempotency_key: Mapped[str | None] = mapped_column(String(96), unique=True)
    created_at: Mapped[datetime] = _now_col()


class ProviderService(Base):
    __tablename__ = "provider_services"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider_id: Mapped[int] = mapped_column(Integer, unique=True, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    type: Mapped[str | None] = mapped_column(String(64))
    category: Mapped[str | None] = mapped_column(Text)
    rate: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    min_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    max_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    refill: Mapped[bool | None] = mapped_column(Boolean)
    cancel: Mapped[bool | None] = mapped_column(Boolean)
    description: Mapped[str | None] = mapped_column(Text)
    raw: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    is_available: Mapped[bool] = mapped_column(Boolean, default=True, server_default=sa.true())
    last_seen_at: Mapped[datetime] = _now_col()
    previous_rate: Mapped[Decimal | None] = mapped_column(MONEY)
    rate_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _now_col()


class Category(Base):
    __tablename__ = "categories"
    __table_args__ = (UniqueConstraint("platform", "name", name="uq_categories_platform_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    platform: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=sa.true())
    margin_percent: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = _now_col()


class ShopService(Base):
    __tablename__ = "shop_services"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider_service_id: Mapped[int] = mapped_column(
        ForeignKey("provider_services.id", ondelete="CASCADE"), unique=True
    )
    category_id: Mapped[int] = mapped_column(ForeignKey("categories.id", ondelete="RESTRICT"), index=True)
    display_name: Mapped[str] = mapped_column(String(256), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=sa.true())
    disabled_reason: Mapped[DisabledReason | None] = mapped_column(str_enum(DisabledReason))
    margin_percent: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    custom_min: Mapped[int | None] = mapped_column(Integer)
    custom_max: Mapped[int | None] = mapped_column(Integer)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = _now_col()

    provider_service: Mapped[ProviderService] = relationship(lazy="joined", innerjoin=True)
    category: Mapped[Category] = relationship(lazy="joined", innerjoin=True)

    @property
    def min_qty(self) -> int:
        base = self.provider_service.min_qty
        if self.custom_min is not None:
            return max(base, self.custom_min)
        return base

    @property
    def max_qty(self) -> int:
        base = self.provider_service.max_qty
        if self.custom_max is not None:
            return min(base, self.custom_max)
        return base

    @property
    def visible(self) -> bool:
        return self.enabled and self.provider_service.is_available and self.category.enabled


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        Index("ix_orders_status_next_check", "status", "next_check_at"),
        CheckConstraint("quantity > 0", name="quantity_positive"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    shop_service_id: Mapped[int] = mapped_column(ForeignKey("shop_services.id", ondelete="RESTRICT"))
    service_name: Mapped[str] = mapped_column(String(256), nullable=False)
    link: Mapped[str] = mapped_column(String(512), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    price_per_1000: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    charge: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    provider_rate: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    fx_rate: Mapped[Decimal] = mapped_column(RATE, nullable=False)
    provider_order_id: Mapped[int | None] = mapped_column(BigInteger, index=True)
    provider_charge: Mapped[Decimal | None] = mapped_column(MONEY)
    provider_currency: Mapped[str | None] = mapped_column(String(8))
    provider_status: Mapped[str | None] = mapped_column(String(64))
    cost: Mapped[Decimal | None] = mapped_column(MONEY)
    profit: Mapped[Decimal | None] = mapped_column(MONEY)
    status: Mapped[OrderStatus] = mapped_column(str_enum(OrderStatus), nullable=False, index=True)
    start_count: Mapped[int | None] = mapped_column(BigInteger)
    remains: Mapped[int | None] = mapped_column(BigInteger)
    refunded_amount: Mapped[Decimal] = mapped_column(MONEY, default=Decimal(0), server_default="0")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    first_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checks: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    unknown_status_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    unknown_alerted: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa.false())
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now_col()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Invoice(Base):
    __tablename__ = "invoices"
    __table_args__ = (Index("ix_invoices_network_amount", "network", "amount"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    code: Mapped[str] = mapped_column(String(16), unique=True, nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    network: Mapped[str] = mapped_column(String(16), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    requested_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    amount: Mapped[Decimal] = mapped_column(CRYPTO, nullable=False)
    rate: Mapped[Decimal] = mapped_column(RATE, nullable=False)
    credited_amount: Mapped[Decimal | None] = mapped_column(MONEY)
    address: Mapped[str] = mapped_column(String(128), nullable=False)
    comment: Mapped[str | None] = mapped_column(String(32))
    status: Mapped[InvoiceStatus] = mapped_column(str_enum(InvoiceStatus), nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reserved_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    paid_transfer_id: Mapped[int | None] = mapped_column(
        ForeignKey("chain_transfers.id", ondelete="SET NULL", use_alter=True, name="fk_invoices_paid_transfer")
    )
    chat_id: Mapped[int | None] = mapped_column(BigInteger)
    message_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = _now_col()
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    canceled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ChainTransfer(Base):
    __tablename__ = "chain_transfers"
    __table_args__ = (UniqueConstraint("network", "tx_id", "sub_index", name="uq_chain_transfers_network_tx_sub"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    network: Mapped[str] = mapped_column(String(16), nullable=False)
    tx_id: Mapped[str] = mapped_column(String(128), nullable=False)
    sub_index: Mapped[str] = mapped_column(String(160), nullable=False)
    from_address: Mapped[str | None] = mapped_column(String(128))
    to_address: Mapped[str] = mapped_column(String(128), nullable=False)
    token_contract: Mapped[str | None] = mapped_column(String(128))
    amount: Mapped[Decimal] = mapped_column(CRYPTO, nullable=False)
    block_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    comment: Mapped[str | None] = mapped_column(String(256))
    status: Mapped[TransferStatus] = mapped_column(str_enum(TransferStatus), nullable=False, index=True)
    reason: Mapped[str | None] = mapped_column(String(64))
    invoice_id: Mapped[int | None] = mapped_column(ForeignKey("invoices.id", ondelete="SET NULL"))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    credited_amount: Mapped[Decimal | None] = mapped_column(MONEY)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    raw: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = _now_col()
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WatcherState(Base):
    __tablename__ = "watcher_state"

    network: Mapped[str] = mapped_column(String(16), primary_key=True)
    cursor: Mapped[str | None] = mapped_column(String(64))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    failing_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    alerted: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa.false())


class Ticket(Base):
    __tablename__ = "tickets"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    category: Mapped[TicketCategory] = mapped_column(str_enum(TicketCategory), nullable=False)
    status: Mapped[TicketStatus] = mapped_column(str_enum(TicketStatus), nullable=False, index=True)
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id", ondelete="SET NULL"))
    invoice_id: Mapped[int | None] = mapped_column(ForeignKey("invoices.id", ondelete="SET NULL"))
    tx_hash: Mapped[str | None] = mapped_column(String(128))
    assigned_to_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    awaiting: Mapped[str] = mapped_column(String(8), default="staff", server_default="staff")
    created_at: Mapped[datetime] = _now_col()
    last_activity_at: Mapped[datetime] = _now_col()
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    close_reason: Mapped[str | None] = mapped_column(String(32))


class TicketMessage(Base):
    __tablename__ = "ticket_messages"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id", ondelete="CASCADE"), index=True)
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    is_staff: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa.false())
    is_internal_note: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa.false())
    text: Mapped[str | None] = mapped_column(Text)
    media_type: Mapped[str | None] = mapped_column(String(16))
    file_id: Mapped[str | None] = mapped_column(String(256))
    created_at: Mapped[datetime] = _now_col()


class MessageRef(Base):
    __tablename__ = "message_refs"
    __table_args__ = (UniqueConstraint("chat_id", "message_id", name="uq_message_refs_chat_message"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    message_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = _now_col()


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class QuickReply(Base):
    __tablename__ = "quick_replies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(64), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = _now_col()


class Broadcast(Base):
    __tablename__ = "broadcasts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    text: Mapped[str | None] = mapped_column(Text)
    photo_file_id: Mapped[str | None] = mapped_column(String(256))
    button_text: Mapped[str | None] = mapped_column(String(64))
    button_url: Mapped[str | None] = mapped_column(String(512))
    status: Mapped[BroadcastStatus] = mapped_column(str_enum(BroadcastStatus), nullable=False, index=True)
    total: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    sent: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    failed: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    blocked: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    cursor: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    progress_chat_id: Mapped[int | None] = mapped_column(BigInteger)
    progress_message_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = _now_col()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AdminAuditLog(Base):
    __tablename__ = "admin_audit_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    target: Mapped[str | None] = mapped_column(String(128))
    before: Mapped[Any] = mapped_column(JSONB, nullable=True)
    after: Mapped[Any] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


ALL_TABLES = [m.__tablename__ for m in Base.__subclasses__()]
