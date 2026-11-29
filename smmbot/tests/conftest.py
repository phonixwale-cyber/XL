from __future__ import annotations

import os
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.enums import Role
from app.db.models import Base, Category, ProviderService, ShopService, User
from app.db.session import create_engine, create_sessionmaker
from app.services.fx import CryptoPriceService, FxService
from app.services.settings import FxSnapshot, SettingsService
from app.utils.timeutil import utcnow

TEST_DB_URL = os.environ.get("TEST_DATABASE_URL", "postgresql+asyncpg://postgres@localhost:5432/smm_test")
TEST_REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/15")

OWNER_TG = 1000
ADMIN_TG = 2000
SUPPORT_TG = 3000
USER_TG = 4000

TRC20_ADDR = "TJPZp3h26cfFoz7mzyxNofcNR7GGenKf8V"
BEP20_ADDR = "0x1111111111111111111111111111111111111111"
TON_ADDR = "UQBvb29vb29vb29vb29vb29vb29vb29vb29vb29vb29vb3J8"


def make_settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "bot_token": "123456:" + "A" * 35,
        "owner_ids": str(OWNER_TG),
        "staff_chat_id": -100500,
        "log_chat_id": -100600,
        "smmfree_api_url": "https://smmfree.test/api/v2",
        "smmfree_api_key": "test-provider-key",
        "database_url": TEST_DB_URL,
        "redis_url": TEST_REDIS_URL,
        "shop_currency": "USD",
        "default_margin_percent": "50",
        "trc20_address": TRC20_ADDR,
        "trongrid_api_key": "trongrid-key",
        "trongrid_api_url": "https://trongrid.test",
        "bep20_address": BEP20_ADDR,
        "bsc_rpc_urls": "https://rpc1.test,https://rpc2.test",
        "bsc_confirmations": 15,
        "ton_address": TON_ADDR,
        "toncenter_api_key": "toncenter-key",
        "toncenter_api_url": "https://toncenter.test/api/v2",
        "log_dir": "/tmp/smmbot-test-logs",
        "data_dir": "/tmp/smmbot-test-data",
    }
    base.update(overrides)
    return Settings(_env_file=None, **base)  # type: ignore[call-arg]


@pytest.fixture(scope="session")
def config() -> Settings:
    return make_settings()


@pytest.fixture(scope="session")
async def engine() -> AsyncIterator[AsyncEngine]:
    eng = create_engine(TEST_DB_URL, pool_size=20)
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield eng
    await eng.dispose()


@pytest.fixture
async def sessionmaker(engine: AsyncEngine) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    yield create_sessionmaker(engine)
    tables = ", ".join(t.name for t in reversed(Base.metadata.sorted_tables))
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE TABLE {tables} RESTART IDENTITY CASCADE"))


@pytest.fixture
async def session(sessionmaker: async_sessionmaker[AsyncSession]) -> AsyncIterator[AsyncSession]:
    async with sessionmaker() as s:
        yield s


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    r = Redis.from_url(TEST_REDIS_URL, decode_responses=False)
    await r.flushdb()
    yield r
    await r.flushdb()
    await r.aclose()


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as client:
        yield client


@pytest.fixture
def fx(config: Settings, http: httpx.AsyncClient) -> FxService:
    return FxService(config, http, sources=[])


@pytest.fixture
def prices(http: httpx.AsyncClient) -> CryptoPriceService:
    return CryptoPriceService(http, sources=[])


async def set_fx(session: AsyncSession, config: Settings, rate: str = "80") -> None:
    await SettingsService(session, config).save_fx_snapshot(FxSnapshot(Decimal(rate), utcnow(), "test"))
    await session.commit()


async def create_user(
    session: AsyncSession,
    tg_id: int = USER_TG,
    *,
    balance: str = "0",
    role: Role = Role.USER,
    username: str | None = None,
) -> User:
    from app.db.enums import LedgerType
    from app.services.wallet import WalletService

    user = User(tg_id=tg_id, username=username or f"user{tg_id}", first_name=f"Name{tg_id}", role=role)
    session.add(user)
    await session.flush()
    if Decimal(balance) > 0:
        await WalletService(session).credit(user.id, Decimal(balance), LedgerType.ADMIN_CREDIT, comment="seed")
    await session.commit()
    await session.refresh(user)
    return user


async def create_service(
    session: AsyncSession,
    *,
    provider_id: int = 101,
    name: str = "Instagram Followers HQ",
    rate: str = "100",
    min_qty: int = 100,
    max_qty: int = 10000,
    platform: str = "Instagram",
    category: str = "Followers",
    enabled: bool = True,
    refill: bool | None = True,
    cancel: bool | None = False,
) -> ShopService:
    from sqlalchemy import select

    cat = (
        await session.execute(select(Category).where(Category.platform == platform, Category.name == category))
    ).scalar_one_or_none()
    if cat is None:
        cat = Category(platform=platform, name=category, display_name=category)
        session.add(cat)
        await session.flush()
    prov = ProviderService(
        provider_id=provider_id,
        name=name,
        rate=Decimal(rate),
        min_qty=min_qty,
        max_qty=max_qty,
        refill=refill,
        cancel=cancel,
        raw={"service": provider_id},
        is_available=True,
    )
    session.add(prov)
    await session.flush()
    svc = ShopService(provider_service_id=prov.id, category_id=cat.id, display_name=name, enabled=enabled)
    session.add(svc)
    await session.commit()
    return (await session.execute(select(ShopService).where(ShopService.id == svc.id))).scalar_one()
