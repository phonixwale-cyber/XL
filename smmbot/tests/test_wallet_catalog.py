from __future__ import annotations

import asyncio
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.db.enums import DisabledReason, LedgerType, Role
from app.db.models import BalanceLedger, Category, ProviderService, ShopService, User
from app.provider.client import ProviderServiceInfo, parse_services
from app.services.catalog import (
    CatalogService,
    derive_platform_category,
    detect_category,
    detect_platform,
    is_supported_type,
    platform_key,
)
from app.services.users import UserService, referral_bonus
from app.services.wallet import InsufficientFundsError, WalletError, WalletService
from tests.conftest import OWNER_TG, create_service, create_user


async def test_credit_debit_and_ledger_integrity(session):
    user = await create_user(session, balance="10")
    w = WalletService(session)
    res = await w.debit(user.id, Decimal("3.50"), LedgerType.ORDER_CHARGE, reference="order:1")
    assert res.balance_after == Decimal("6.50")
    await w.credit(user.id, Decimal("1.25"), LedgerType.REFUND, reference="order:1")
    await w.credit(user.id, Decimal("5"), LedgerType.DEPOSIT)
    await session.commit()
    await session.refresh(user)
    assert user.balance == Decimal("12.75")
    assert user.total_deposited == Decimal(5)
    assert user.total_spent == Decimal("2.25")
    assert await w.ledger_sum(user.id) == user.balance
    assert await w.audit() == []
    rows = (await session.execute(select(BalanceLedger).order_by(BalanceLedger.id))).scalars().all()
    assert [r.balance_after for r in rows] == [Decimal(10), Decimal("6.5"), Decimal("7.75"), Decimal("12.75")]


async def test_insufficient_funds(session):
    user = await create_user(session, balance="1")
    with pytest.raises(InsufficientFundsError) as exc:
        await WalletService(session).debit(user.id, Decimal(2), LedgerType.ORDER_CHARGE)
    assert exc.value.shortfall == Decimal(1)


async def test_wallet_validation(session):
    user = await create_user(session)
    w = WalletService(session)
    with pytest.raises(WalletError):
        await w.credit(user.id, Decimal(1), LedgerType.ORDER_CHARGE)
    with pytest.raises(WalletError):
        await w.debit(user.id, Decimal(1), LedgerType.DEPOSIT)
    with pytest.raises(WalletError):
        await w.credit(user.id, Decimal(0), LedgerType.DEPOSIT)
    with pytest.raises(WalletError):
        await w.debit(user.id, Decimal(-1), LedgerType.ADMIN_DEBIT)
    from sqlalchemy.exc import IntegrityError

    with pytest.raises((WalletError, IntegrityError)):
        await w.credit(999999, Decimal(1), LedgerType.DEPOSIT)
    await session.rollback()
    with pytest.raises(WalletError):
        await w.debit(999999, Decimal(1), LedgerType.ADMIN_DEBIT)


async def test_idempotent_credit(session):
    user = await create_user(session)
    w = WalletService(session)
    assert await w.credit(user.id, Decimal(5), LedgerType.DEPOSIT, idempotency_key="dep:1") is not None
    assert await w.credit(user.id, Decimal(5), LedgerType.DEPOSIT, idempotency_key="dep:1") is None
    await session.commit()
    await session.refresh(user)
    assert user.balance == Decimal(5)


async def test_audit_detects_mismatch(session):
    user = await create_user(session, balance="5")
    user.balance = Decimal(7)  # simulate corruption outside the wallet
    await session.commit()
    mism = await WalletService(session).audit()
    assert len(mism) == 1 and mism[0].balance == Decimal(7) and mism[0].ledger_sum == Decimal(5)


async def test_concurrent_debits_cannot_overdraw(sessionmaker):
    async with sessionmaker() as s:
        user = await create_user(s, balance="10")

    async def spend() -> bool:
        async with sessionmaker() as s:
            try:
                await WalletService(s).debit(user.id, Decimal(6), LedgerType.ORDER_CHARGE)
                await asyncio.sleep(0.05)
                await s.commit()
                return True
            except InsufficientFundsError:
                await s.rollback()
                return False

    results = await asyncio.gather(*[spend() for _ in range(5)])
    assert results.count(True) == 1
    async with sessionmaker() as s:
        u = await s.get(User, user.id)
        assert u is not None and u.balance == Decimal(4)
        assert await WalletService(s).audit() == []


def test_referral_bonus():
    assert referral_bonus(Decimal("10.37"), Decimal(5)) == Decimal("0.51")
    assert referral_bonus(Decimal(10), Decimal(0)) == Decimal(0)


@pytest.mark.parametrize(
    ("name", "category", "platform"),
    [
        ("Instagram Followers HQ", None, "Instagram"),
        ("IG Likes", None, "Instagram"),
        ("YouTube Views", None, "YouTube"),
        ("TikTok Views", None, "TikTok"),
        ("Telegram Post Views", None, "Telegram"),
        ("Facebook Page Likes", None, "Facebook"),
        ("Twitter Followers", None, "X/Twitter"),
        ("X Followers Real", None, "X/Twitter"),
        ("Spotify Plays", None, "Spotify"),
        ("Random thing", None, "Other"),
        ("Followers HQ", "Instagram Followers", "Instagram"),
    ],
)
def test_detect_platform(name, category, platform):
    assert detect_platform(name, category) == platform


def test_detect_category_and_derive():
    assert detect_category("Instagram Followers HQ") == "Followers"
    assert detect_category("Story views") == "Story Views"
    assert detect_category("Channel Members") == "Members"
    assert detect_category("Weird") == "Other"
    info = ProviderServiceInfo(id=1, name="TikTok Likes", rate=Decimal(1), min=1, max=2)
    assert derive_platform_category(info) == ("TikTok", "Likes")
    info2 = ProviderServiceInfo(id=2, name="Likes", rate=Decimal(1), min=1, max=2, category="TikTok Likes [Fast]")
    assert derive_platform_category(info2) == ("TikTok", "TikTok Likes [Fast]")
    assert is_supported_type(None) and is_supported_type("Default") and not is_supported_type("Package")
    assert len(platform_key("Instagram")) == 8


async def test_service_sync_lifecycle(session):
    import json
    from pathlib import Path

    payload = json.loads((Path(__file__).parent / "fixtures" / "provider_services_sample.json").read_text())
    services, _ = parse_services(payload)
    cat = CatalogService(session)
    result = await cat.sync(services)
    await session.commit()
    assert result.created == 7 and result.unsupported == 1
    custom = (
        await session.execute(select(ShopService).join(ProviderService).where(ProviderService.provider_id == 3))
    ).scalar_one()
    assert not custom.enabled and custom.disabled_reason == DisabledReason.UNSUPPORTED_TYPE
    platforms = await cat.platforms()
    assert "Instagram" in platforms and platforms[-1] == "Other"
    assert await cat.resolve_platform(platform_key("YouTube")) == "YouTube"
    assert await cat.resolve_platform("zzzzzzzz") is None

    # price change + removal
    changed = [s for s in services if s.id != 6]
    changed[0].rate = Decimal("15")
    result2 = await cat.sync(changed)
    await session.commit()
    assert result2.removed == 1 and result2.price_changes == [(1, Decimal("12.5"), Decimal("15"))]
    spotify = (
        await session.execute(select(ShopService).join(ProviderService).where(ProviderService.provider_id == 6))
    ).scalar_one()
    assert not spotify.enabled and spotify.disabled_reason == DisabledReason.PROVIDER_REMOVED
    assert (await cat.recent_price_changes())[0].provider_id == 1

    # restore re-enables
    result3 = await cat.sync(services)
    await session.commit()
    await session.refresh(spotify)
    assert result3.restored == 1 and spotify.enabled
    counts = await cat.counts()
    assert counts["total"] == 7 and counts["visible"] == 6


async def test_catalog_queries_and_search(session):
    svc = await create_service(session, provider_id=1, name="Instagram Followers HQ")
    await create_service(session, provider_id=2, name="Instagram Likes Fast", category="Likes")
    hidden = await create_service(session, provider_id=3, name="Instagram Followers Hidden", enabled=False)
    cat = CatalogService(session)
    cats = await cat.categories("Instagram")
    assert {c.name for c in cats} == {"Followers", "Likes"}
    assert len(await cat.all_categories("Instagram")) == 2
    services = await cat.services_in_category(svc.category_id)
    assert [s.id for s in services] == [svc.id]
    assert len(await cat.all_services_in_category(svc.category_id)) == 2
    assert [s.id for s in await cat.search("followers")] == [svc.id]
    assert len(await cat.search("followers", include_hidden=True)) == 2
    assert [s.id for s in await cat.search(str(svc.id))] == [svc.id]
    assert await cat.search(str(hidden.id)) == []
    assert await cat.search("   ") == []
    assert await cat.get_visible(hidden.id) is None
    assert (await cat.get(hidden.id)) is not None
    await cat.disable_invalid_service(svc.id)
    assert await cat.get_visible(svc.id) is None
    moved = await cat.move_service(hidden, "TikTok", "Followers")
    assert moved.platform == "TikTok" and hidden.category.platform == "TikTok"
    assert "TikTok" in await cat.all_platforms()
    assert await cat.shop_service_for_provider(hidden.provider_service_id) is not None


async def test_shop_service_limits(session):
    svc = await create_service(session, min_qty=100, max_qty=1000)
    svc.custom_min = 50
    svc.custom_max = 5000
    assert svc.min_qty == 100 and svc.max_qty == 1000
    svc.custom_min = 200
    svc.custom_max = 500
    assert svc.min_qty == 200 and svc.max_qty == 500
    assert svc.visible
    svc.category.enabled = False
    assert not svc.visible
    assert isinstance(svc.category, Category)


async def test_user_upsert_roles_and_find(session, config):
    us = UserService(session, config)
    owner, created = await us.upsert(OWNER_TG, "Boss", "B", None)
    assert created and owner.role == Role.OWNER
    user, created = await us.upsert(555, "someone", "S", "L")
    assert created and user.role == Role.USER
    again, created = await us.upsert(555, "renamed", "S", "L")
    assert not created and again.username == "renamed"
    assert (await us.find("@RENAMED")).id == user.id
    assert (await us.find("renamed")).id == user.id
    assert (await us.find("555")).id == user.id
    assert (await us.find(f"#{user.id}")).id == user.id
    assert await us.find("") is None
    assert await us.find("bad name!") is None
    assert await us.find("o999") is None
    # referral
    assert not await us.set_referrer(user, 555)  # self
    assert await us.set_referrer(user, OWNER_TG)
    assert not await us.set_referrer(user, OWNER_TG)  # fixed at first
    assert await us.referral_count(owner.id) == 1
    # roles
    staff = await us.set_role(777, Role.SUPPORT)
    assert staff.role == Role.SUPPORT
    await us.set_role(555, Role.ADMIN)
    assert {u.tg_id for u in await us.staff()} == {OWNER_TG, 777, 555}
    assert OWNER_TG in await us.staff_tg_ids()
    await us.set_ban(user, True, "spam")
    assert user.is_banned and user.ban_reason == "spam"
    await us.set_ban(user, False, None)
    assert not user.is_banned and user.ban_reason is None
    await us.mark_blocked(555)
    await session.commit()
    await session.refresh(user)
    assert user.bot_blocked
    assert user.display_name == "S L"
    # demotion when removed from OWNER_IDS
    stale = await us.set_role(888, Role.OWNER)
    refreshed, _ = await us.upsert(888, None, None, None)
    assert refreshed.role == Role.ADMIN and stale.id == refreshed.id
