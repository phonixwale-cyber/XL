"""Application configuration loaded from environment variables / `.env`.

Every variable is validated on startup. A missing or invalid value produces a clear,
human-readable message naming the variable (secrets are never echoed back).
"""

from __future__ import annotations

import sys
from decimal import Decimal
from functools import cached_property
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from app.payments.addresses import is_valid_evm_address, is_valid_tron_address, parse_ton_address

SECRET_FIELDS = ("bot_token", "smmfree_api_key", "trongrid_api_key", "toncenter_api_key")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Telegram
    bot_token: SecretStr
    owner_ids: Annotated[list[int], NoDecode]
    staff_chat_id: int | None = None
    log_chat_id: int | None = None

    # Provider
    smmfree_api_url: str = "https://smmfree.com/api/v2"
    smmfree_api_key: SecretStr | None = None

    # Infrastructure
    database_url: str
    redis_url: str

    # Shop
    shop_currency: Literal["USD", "INR"] = "USD"
    default_margin_percent: Decimal = Decimal("50")
    timezone: str = "Asia/Kolkata"

    # Payments
    trc20_address: str | None = None
    trongrid_api_key: SecretStr | None = None
    trongrid_api_url: str = "https://api.trongrid.io"
    bep20_address: str | None = None
    bsc_rpc_urls: Annotated[list[str], NoDecode] = Field(default_factory=list)
    bsc_confirmations: int = 15
    bsc_log_block_range: int = 200
    ton_address: str | None = None
    toncenter_api_key: SecretStr | None = None
    toncenter_api_url: str = "https://toncenter.com/api/v2"
    min_deposit: Decimal = Decimal("1")
    invoice_expiry_minutes: int = 30

    # Runtime
    log_level: str = "INFO"
    log_dir: str = "logs"
    data_dir: str = "data"

    @model_validator(mode="before")
    @classmethod
    def _empty_to_none(cls, data: Any) -> Any:
        if isinstance(data, dict):
            return {k: (None if isinstance(v, str) and v.strip() == "" else v) for k, v in data.items()}
        return data

    @field_validator("bot_token")
    @classmethod
    def _check_token(cls, v: SecretStr) -> SecretStr:
        raw = v.get_secret_value().strip()
        left, _, right = raw.partition(":")
        if not left.isdigit() or len(right) < 20:
            raise ValueError("must look like '123456789:AA...' (get it from @BotFather)")
        return SecretStr(raw)

    @field_validator("owner_ids", mode="before")
    @classmethod
    def _parse_owner_ids(cls, v: Any) -> list[int]:
        if v is None:
            raise ValueError("at least one Telegram user ID is required")
        if isinstance(v, int):
            return [v]
        if isinstance(v, str):
            parts = [p.strip() for p in v.replace(";", ",").split(",") if p.strip()]
            try:
                ids = [int(p) for p in parts]
            except ValueError as exc:
                raise ValueError("must be a comma-separated list of numeric Telegram user IDs") from exc
        elif isinstance(v, list):
            ids = [int(x) for x in v]
        else:
            raise ValueError("must be a comma-separated list of numeric Telegram user IDs")
        if not ids:
            raise ValueError("at least one Telegram user ID is required")
        if any(i <= 0 for i in ids):
            raise ValueError("user IDs must be positive numbers")
        return ids

    @field_validator("bsc_rpc_urls", mode="before")
    @classmethod
    def _parse_rpc_urls(cls, v: Any) -> list[str]:
        if v is None:
            return []
        raw = v.split(",") if isinstance(v, str) else list(v)
        urls = [str(p).strip() for p in raw if str(p).strip()]
        for url in urls:
            if not url.startswith(("https://", "http://")):
                raise ValueError(f"each RPC URL must start with https:// (got '{url[:40]}')")
        return urls

    @field_validator("database_url")
    @classmethod
    def _check_db_url(cls, v: str) -> str:
        v = v.strip()
        if v.startswith("postgres://"):
            v = "postgresql://" + v[len("postgres://") :]
        if v.startswith("postgresql://"):
            v = "postgresql+asyncpg://" + v[len("postgresql://") :]
        if not v.startswith("postgresql+asyncpg://"):
            raise ValueError("must be a PostgreSQL URL like postgresql+asyncpg://user:pass@host:5432/db")
        return v

    @field_validator("redis_url")
    @classmethod
    def _check_redis_url(cls, v: str) -> str:
        v = v.strip()
        if not v.startswith(("redis://", "rediss://", "unix://")):
            raise ValueError("must look like redis://host:6379/0")
        return v

    @field_validator("smmfree_api_url", "trongrid_api_url", "toncenter_api_url")
    @classmethod
    def _check_https(cls, v: str) -> str:
        v = v.strip().rstrip("/")
        if not v.startswith(("https://", "http://")):
            raise ValueError("must be an http(s) URL")
        return v

    @field_validator("shop_currency", mode="before")
    @classmethod
    def _upper_currency(cls, v: Any) -> Any:
        return v.strip().upper() if isinstance(v, str) else v

    @field_validator("default_margin_percent")
    @classmethod
    def _check_margin(cls, v: Decimal) -> Decimal:
        if v < 0 or v > 10000:
            raise ValueError("must be between 0 and 10000")
        return v

    @field_validator("timezone")
    @classmethod
    def _check_tz(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("must be a valid IANA time zone such as Asia/Kolkata") from exc
        return v

    @field_validator("trc20_address")
    @classmethod
    def _check_trc20(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if not is_valid_tron_address(v):
            raise ValueError("must be a valid TRON address starting with 'T'")
        return v

    @field_validator("bep20_address")
    @classmethod
    def _check_bep20(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if not is_valid_evm_address(v):
            raise ValueError("must be a 0x-prefixed 40-hex-character BNB Smart Chain address")
        return v

    @field_validator("ton_address")
    @classmethod
    def _check_ton(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        try:
            parse_ton_address(v)
        except ValueError as exc:
            raise ValueError("must be a valid TON address (EQ.../UQ... or 0:hex)") from exc
        return v

    @field_validator("bsc_confirmations")
    @classmethod
    def _check_confirmations(cls, v: int) -> int:
        if not 1 <= v <= 500:
            raise ValueError("must be between 1 and 500")
        return v

    @field_validator("bsc_log_block_range")
    @classmethod
    def _check_range(cls, v: int) -> int:
        if not 10 <= v <= 5000:
            raise ValueError("must be between 10 and 5000")
        return v

    @field_validator("min_deposit")
    @classmethod
    def _check_min_deposit(cls, v: Decimal) -> Decimal:
        if v <= 0:
            raise ValueError("must be greater than 0")
        return v

    @field_validator("invoice_expiry_minutes")
    @classmethod
    def _check_expiry(cls, v: int) -> int:
        if not 5 <= v <= 1440:
            raise ValueError("must be between 5 and 1440 minutes")
        return v

    @field_validator("log_level")
    @classmethod
    def _check_log_level(cls, v: str) -> str:
        v = v.strip().upper()
        if v not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
            raise ValueError("must be DEBUG, INFO, WARNING or ERROR")
        return v

    # ----- derived helpers -----
    @cached_property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def is_owner(self, tg_id: int) -> bool:
        return tg_id in self.owner_ids

    @property
    def trc20_configured(self) -> bool:
        return bool(self.trc20_address and self.trongrid_api_key)

    @property
    def bep20_configured(self) -> bool:
        return bool(self.bep20_address and self.bsc_rpc_urls)

    @property
    def ton_configured(self) -> bool:
        return bool(self.ton_address)

    def secret_values(self) -> list[str]:
        """All secret strings (for log redaction)."""
        values: list[str] = []
        for name in SECRET_FIELDS:
            secret = getattr(self, name)
            if secret is not None:
                values.append(secret.get_secret_value())
        if "@" in self.database_url and ":" in self.database_url.split("@", 1)[0]:
            creds = self.database_url.split("://", 1)[-1].split("@", 1)[0]
            password = creds.split(":", 1)[-1]
            if password:
                values.append(password)
        return [v for v in values if len(v) >= 6]


def format_validation_error(exc: ValidationError) -> str:
    lines = ["Configuration error — please fix your .env file:"]
    for err in exc.errors():
        loc = err.get("loc") or ("?",)
        name = str(loc[0]).upper()
        msg = str(err.get("msg", "invalid value"))
        if err.get("type") == "missing":
            msg = "is required but missing"
        msg = msg.removeprefix("Value error, ")
        lines.append(f"  • {name}: {msg}")
    return "\n".join(lines)


def load_settings(**overrides: Any) -> Settings:
    """Load settings or exit with a readable message for every invalid variable."""
    try:
        return Settings(**overrides)
    except ValidationError as exc:
        print(format_validation_error(exc), file=sys.stderr)
        raise SystemExit(2) from None
