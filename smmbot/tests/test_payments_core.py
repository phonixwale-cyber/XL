"""Invoices (unique amounts, reservation), matching rules, crediting (exactly once), referrals."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.db.enums import InvoiceStatus, LedgerType, TransferStatus
from app.db.models import BalanceLedger, ChainTransfer, Invoice, User
from app.payments.base import IncomingTransfer
from app.payments.invoices import (
    RESERVE_GRACE,
    AmountOutOfRangeError,
    InvoiceService,
    NoFreeAmountError,
    allocate_unique_amount,
    generate_code,
)
from app.payments.matcher import (
    InvoiceCandidate,
    MatchReason,
    comment_credit_rate,
    credit_value,
    match_comment,
    match_unique_amount,
    normalize_comment,
)
from app.payments.processor import CreditError, PaymentProcessor
from app.payments.trc20 import USDT_TRC20
from app.services.settings import SettingsService
from app.services.wallet import WalletService
from app.utils.timeutil import utcnow
from tests.conftest import BEP20_ADDR, OWNER_TG, TON_ADDR, TRC20_ADDR, USER_TG, create_user, set_fx

NOW = utcnow()


def cand(**kw) -> InvoiceCandidate:
    base = {
        "id": 1,
        "user_id": 1,
        "amount": Decimal("10.37"),
        "status": InvoiceStatus.PENDING,
        "created_at": NOW - timedelta(minutes=5),
        "expires_at": NOW + timedelta(minutes=25),
        "reserved_until": NOW + timedelta(minutes=40),
        "rate": Decimal(1),
        "comment": None,
    }
    base.update(kw)
    return InvoiceCandidate(**base)


def trc(amount: str = "10.37", **kw) -> IncomingTransfer:
    base = {
        "network": "trc20",
        "tx_id": "tx1",
        "sub_index": "a:1",
        "to_address": TRC20_ADDR,
        "amount": Decimal(amount),
        "block_time": NOW,
        "token_contract": USDT_TRC20,
    }
    base.update(kw)
    return IncomingTransfer(**base)


# ------------------------------------------------------------------ allocation
def test_generate_code_format():
    code = generate_code()
    assert code.startswith("INV-") and len(code) == 10 and "O" not in code[4:] and "0" not in code[4:]


def test_allocate_unique_amount_and_widening():
    amount = allocate_unique_amount(Decimal("10.00"), set())
    assert Decimal("10.01") <= amount <= Decimal("10.99")
    taken = {Decimal("10.00") + Decimal(c) / 100 for c in range(1, 100)}
    widened = allocate_unique_amount(Decimal("10.00"), taken)
    assert Decimal("11.01") <= widened <= Decimal("11.99")
    everything = {Decimal("10.00") + Decimal(c) / 100 for c in range(1, 2001)}
    with pytest.raises(NoFreeAmountError):
        allocate_unique_amount(Decimal("10.00"), everything)


async def test_invoice_unique_amounts_and_reservation(ctx):
    net = ctx.networks["trc20"]
    async with ctx.sessionmaker() as s:
        await set_fx(s, ctx.config, "80")
        users = [await create_user(s, 9000 + i) for i in range(30)]
        service = InvoiceService(s, ctx.config, ctx.fx, ctx.prices)
        amounts = []
        for u in users:
            inv = await service.create(u, net, Decimal(10))
            amounts.append(inv.amount)
            assert inv.reserved_until - inv.expires_at == RESERVE_GRACE
            assert inv.address == TRC20_ADDR and inv.comment is None and inv.rate == Decimal(1)
        await s.commit()
    assert len(set(amounts)) == 30


async def test_concurrent_invoice_allocation_never_collides(ctx):
    net = ctx.networks["bep20"]
    async with ctx.sessionmaker() as s:
        await set_fx(s, ctx.config, "80")
        users = [await create_user(s, 9100 + i) for i in range(12)]

    async def make(user: User) -> Decimal:
        async with ctx.sessionmaker() as s:
            inv = await InvoiceService(s, ctx.config, ctx.fx, ctx.prices).create(user, net, Decimal(25))
            await s.commit()
            return inv.amount

    amounts = await asyncio.gather(*[make(u) for u in users])
    assert len(set(amounts)) == len(amounts)


async def test_new_invoice_cancels_old_but_keeps_slot(ctx):
    net = ctx.networks["trc20"]
    async with ctx.sessionmaker() as s:
        await set_fx(s, ctx.config, "80")
        user = await create_user(s, USER_TG)
        service = InvoiceService(s, ctx.config, ctx.fx, ctx.prices)
        first = await service.create(user, net, Decimal(10))
        second = await service.create(user, net, Decimal(10))
        await s.commit()
        await s.refresh(first)
        assert first.status == InvoiceStatus.CANCELED and second.status == InvoiceStatus.PENDING
        assert first.amount != second.amount
        assert await service.has_active("trc20")
        with pytest.raises(AmountOutOfRangeError):
            await service.create(user, net, Decimal("0.5"))
        await SettingsService(s, ctx.config).set_decimal("min_deposit", Decimal(5))
        with pytest.raises(AmountOutOfRangeError):
            await service.create(user, net, Decimal(4))
        assert await service.cancel(second)
        assert not await service.cancel(second)
        assert await service.find_by_code(second.code.lower(), user.id) is not None
        assert await service.get_for_user(user.id, second.id) is not None
        assert await service.get_for_user(user.id + 1, second.id) is None
        assert len(await service.recent_for_user(user.id)) == 2


async def test_ton_invoice_uses_comment_and_locked_rate(ctx):
    net = ctx.networks["ton"]
    async with ctx.sessionmaker() as s:
        await set_fx(s, ctx.config, "80")
        user = await create_user(s, USER_TG)
        inv = await InvoiceService(s, ctx.config, ctx.fx, ctx.prices).create(user, net, Decimal(10))
        assert inv.comment == inv.code and inv.amount == Decimal("2.00") and inv.rate == Decimal(5)
        assert net.qr_payload(inv).startswith(f"ton://transfer/{TON_ADDR}?amount=2000000000&text=INV-")
        assert net.pay_url(inv).startswith("https://app.tonkeeper.com/transfer/")


async def test_expire_due(ctx):
    net = ctx.networks["trc20"]
    async with ctx.sessionmaker() as s:
        await set_fx(s, ctx.config, "80")
        user = await create_user(s, USER_TG)
        service = InvoiceService(s, ctx.config, ctx.fx, ctx.prices)
        inv = await service.create(user, net, Decimal(10), now=utcnow() - timedelta(hours=1))
        expired = await service.expire_due()
        assert [i.id for i in expired] == [inv.id]
        assert await service.expire_due() == []
        assert not await service.has_active("trc20")


# ------------------------------------------------------------------ matching rules
def test_unique_amount_matching_rules():
    c = cand()
    assert match_unique_amount(trc(), [c], to_our_address=True, expected_contract=USDT_TRC20) == (c, MatchReason.OK)
    assert (
        match_unique_amount(trc(), [c], to_our_address=False, expected_contract=USDT_TRC20)[1]
        == MatchReason.WRONG_ADDRESS
    )
    fake = trc(token_contract="TFakeContract")
    assert (
        match_unique_amount(fake, [c], to_our_address=True, expected_contract=USDT_TRC20)[1] == MatchReason.WRONG_TOKEN
    )
    unconf = trc(confirmed=False)
    assert (
        match_unique_amount(unconf, [c], to_our_address=True, expected_contract=USDT_TRC20)[1]
        == MatchReason.UNCONFIRMED
    )
    wrong = trc("10.36")
    assert (
        match_unique_amount(wrong, [c], to_our_address=True, expected_contract=USDT_TRC20)[1]
        == MatchReason.NO_MATCHING_AMOUNT
    )
    paid = cand(status=InvoiceStatus.PAID)
    assert (
        match_unique_amount(trc(), [paid], to_our_address=True, expected_contract=USDT_TRC20)[1]
        == MatchReason.ALREADY_PAID
    )
    late = trc(block_time=NOW + timedelta(hours=1))
    assert (
        match_unique_amount(late, [c], to_our_address=True, expected_contract=USDT_TRC20)[1]
        == MatchReason.OUTSIDE_WINDOW
    )
    early = trc(block_time=NOW - timedelta(hours=1))
    assert (
        match_unique_amount(early, [c], to_our_address=True, expected_contract=USDT_TRC20)[1]
        == MatchReason.OUTSIDE_WINDOW
    )
    grace = trc(block_time=NOW + timedelta(minutes=30))  # after expiry, before reserved_until -> still matches
    assert match_unique_amount(grace, [c], to_our_address=True, expected_contract=USDT_TRC20)[1] == MatchReason.OK
    canceled = cand(status=InvoiceStatus.CANCELED)
    assert (
        match_unique_amount(trc(), [canceled], to_our_address=True, expected_contract=USDT_TRC20)[1] == MatchReason.OK
    )
    lower = trc(token_contract=USDT_TRC20.lower())
    assert match_unique_amount(lower, [c], to_our_address=True, expected_contract=USDT_TRC20)[1] == MatchReason.OK


def test_comment_matching_rules():
    inv = cand(comment="INV-ABC234", rate=Decimal(5))
    t_ok = IncomingTransfer("ton", "h", "1", TON_ADDR, Decimal(2), NOW, comment="  inv-abc234 ")
    assert normalize_comment(t_ok.comment) == "INV-ABC234"
    assert match_comment(t_ok, inv, to_our_address=True) == (inv, MatchReason.OK)
    assert match_comment(t_ok, inv, to_our_address=False)[1] == MatchReason.WRONG_ADDRESS
    no_comment = IncomingTransfer("ton", "h", "1", TON_ADDR, Decimal(2), NOW)
    assert match_comment(no_comment, inv, to_our_address=True)[1] == MatchReason.MISSING_COMMENT
    assert match_comment(t_ok, None, to_our_address=True)[1] == MatchReason.UNKNOWN_COMMENT
    assert match_comment(t_ok, cand(status=InvoiceStatus.PAID), to_our_address=True)[1] == MatchReason.ALREADY_PAID
    before = IncomingTransfer("ton", "h", "1", TON_ADDR, Decimal(2), NOW - timedelta(hours=1), comment="INV-ABC234")
    assert match_comment(before, inv, to_our_address=True)[1] == MatchReason.OUTSIDE_WINDOW
    unconf = IncomingTransfer("ton", "h", "1", TON_ADDR, Decimal(2), NOW, comment="x", confirmed=False)
    assert match_comment(unconf, inv, to_our_address=True)[1] == MatchReason.UNCONFIRMED


def test_comment_credit_rate_after_expiry():
    inv = cand(rate=Decimal(5))
    assert comment_credit_rate(inv, NOW, None) == Decimal(5)
    after = NOW + timedelta(hours=1)
    assert comment_credit_rate(inv, after, Decimal(4)) == Decimal(4)
    assert comment_credit_rate(inv, after, Decimal(6)) == Decimal(5)
    assert comment_credit_rate(inv, after, None) is None
    assert credit_value(Decimal("2.0049"), Decimal(5)) == Decimal("10.02")


# ------------------------------------------------------------------ processor
async def make_invoice(ctx, network: str, amount: str = "10", tg_id: int = USER_TG) -> Invoice:
    async with ctx.sessionmaker() as s:
        await set_fx(s, ctx.config, "80")
        user = await create_user(s, tg_id)
        inv = await InvoiceService(s, ctx.config, ctx.fx, ctx.prices).create(
            user, ctx.networks[network], Decimal(amount)
        )
        await s.commit()
        return inv


async def process(ctx, network: str, transfer: IncomingTransfer):
    async with ctx.sessionmaker() as s:
        outcome = await PaymentProcessor(s, ctx.config, ctx.fx, ctx.prices).process(ctx.networks[network], transfer)
        await s.commit()
        return outcome


async def test_exact_match_credits_full_amount(ctx):
    inv = await make_invoice(ctx, "trc20")
    outcome = await process(ctx, "trc20", trc(str(inv.amount), block_time=utcnow()))
    assert outcome.status == TransferStatus.MATCHED and outcome.credited == inv.amount
    async with ctx.sessionmaker() as s:
        row = await s.get(Invoice, inv.id)
        user = await s.get(User, inv.user_id)
        assert row.status == InvoiceStatus.PAID and row.credited_amount == inv.amount
        assert user.balance == inv.amount and user.total_deposited == inv.amount
        assert await WalletService(s).audit() == []


async def test_same_transfer_twice_credited_once(ctx):
    inv = await make_invoice(ctx, "trc20")
    tr = trc(str(inv.amount), block_time=utcnow())
    first = await process(ctx, "trc20", tr)
    second = await process(ctx, "trc20", tr)
    assert first is not None and second is None
    async with ctx.sessionmaker() as s:
        assert await s.scalar(select(func.count(ChainTransfer.id))) == 1
        assert (await s.get(User, inv.user_id)).balance == inv.amount


async def test_same_transfer_concurrently_credited_once(ctx):
    inv = await make_invoice(ctx, "bep20")
    tr = IncomingTransfer(
        "bep20", "0xabc", "3", BEP20_ADDR, inv.amount, utcnow(), token_contract=ctx.networks["bep20"].contract.lower()
    )
    results = await asyncio.gather(*[process(ctx, "bep20", tr) for _ in range(4)])
    assert sum(1 for r in results if r is not None) == 1
    async with ctx.sessionmaker() as s:
        assert (await s.get(User, inv.user_id)).balance == inv.amount


async def test_second_payment_to_paid_invoice_is_unmatched(ctx):
    inv = await make_invoice(ctx, "trc20")
    await process(ctx, "trc20", trc(str(inv.amount), block_time=utcnow()))
    other = await process(ctx, "trc20", trc(str(inv.amount), tx_id="tx2", block_time=utcnow()))
    assert other.status == TransferStatus.UNMATCHED and other.reason == MatchReason.ALREADY_PAID


async def test_wrong_amount_and_fake_contract_unmatched(ctx):
    inv = await make_invoice(ctx, "trc20")
    wrong = await process(ctx, "trc20", trc(str(inv.amount + Decimal("0.01")), block_time=utcnow()))
    assert wrong.status == TransferStatus.UNMATCHED and wrong.reason == MatchReason.NO_MATCHING_AMOUNT
    fake = await process(ctx, "trc20", trc(str(inv.amount), tx_id="fake", token_contract="TFake", block_time=utcnow()))
    assert fake.reason == MatchReason.WRONG_TOKEN
    async with ctx.sessionmaker() as s:
        assert (await s.get(Invoice, inv.id)).status == InvoiceStatus.PENDING


async def test_late_usdt_transfer_unmatched(ctx):
    inv = await make_invoice(ctx, "trc20")
    late = await process(ctx, "trc20", trc(str(inv.amount), block_time=inv.reserved_until + timedelta(minutes=1)))
    assert late.reason == MatchReason.OUTSIDE_WINDOW


async def test_ton_comment_match_and_late_payment_rate(ctx):
    inv = await make_invoice(ctx, "ton")
    tr = IncomingTransfer(
        "ton", "hash1", "100", TON_ADDR, Decimal("2.1"), utcnow(), comment=inv.code.lower(), from_address="EQsender"
    )
    outcome = await process(ctx, "ton", tr)
    assert outcome.status == TransferStatus.MATCHED and outcome.credited == Decimal(
        "10.50"
    )  # actual amount x locked rate
    # second payment with the same code -> unmatched
    again = await process(
        ctx, "ton", IncomingTransfer("ton", "hash2", "101", TON_ADDR, Decimal(1), utcnow(), comment=inv.code)
    )
    assert again.reason == MatchReason.ALREADY_PAID
    # payment after expiry -> lower of locked and current rate
    inv2 = await make_invoice(ctx, "ton", tg_id=7777)
    ctx.prices.price = Decimal(4)
    late = IncomingTransfer(
        "ton", "hash3", "102", TON_ADDR, Decimal(2), inv2.expires_at + timedelta(minutes=5), comment=inv2.code
    )
    out_late = await process(ctx, "ton", late)
    assert out_late.credited == Decimal("8.00")
    # no price available after expiry -> unmatched for manual review
    inv3 = await make_invoice(ctx, "ton", tg_id=7778)
    ctx.prices.price = None
    late2 = IncomingTransfer(
        "ton", "hash4", "103", TON_ADDR, Decimal(2), inv3.expires_at + timedelta(minutes=5), comment=inv3.code
    )
    assert (await process(ctx, "ton", late2)).reason == MatchReason.RATE_UNAVAILABLE
    missing = await process(ctx, "ton", IncomingTransfer("ton", "hash5", "104", TON_ADDR, Decimal(1), utcnow()))
    assert missing.reason == MatchReason.MISSING_COMMENT
    raw_addr = IncomingTransfer("ton", "hash6", "105", "0:" + "6f" * 32, Decimal(1), utcnow(), comment="INV-NOPE22")
    assert (await process(ctx, "ton", raw_addr)).reason == MatchReason.UNKNOWN_COMMENT  # raw form recognized as ours


async def test_referral_bonus_on_deposit(ctx):
    async with ctx.sessionmaker() as s:
        referrer = await create_user(s, OWNER_TG + 1)
        user = await create_user(s, USER_TG)
        user.referrer_id = referrer.id
        st = SettingsService(s, ctx.config)
        await st.set("referral_enabled", True)
        await st.set_decimal("referral_percent", Decimal(10))
        await s.commit()
    inv = await make_invoice(ctx, "trc20")
    outcome = await process(ctx, "trc20", trc(str(inv.amount), block_time=utcnow()))
    expected = (inv.amount * Decimal("0.1")).quantize(Decimal("0.01"), rounding="ROUND_DOWN")
    assert outcome.referral_amount == expected and outcome.referrer_tg_id == OWNER_TG + 1
    async with ctx.sessionmaker() as s:
        assert (await s.get(User, referrer.id)).balance == expected
        bonus = (
            await s.execute(select(BalanceLedger).where(BalanceLedger.type == LedgerType.REFERRAL_BONUS))
        ).scalar_one()
        assert bonus.amount == expected


async def test_manual_credit_and_ignore(ctx):
    async with ctx.sessionmaker() as s:
        staff = await create_user(s, OWNER_TG)
        user = await create_user(s, USER_TG)
    out = await process(ctx, "trc20", trc("3.33", block_time=utcnow()))
    assert out.status == TransferStatus.UNMATCHED
    async with ctx.sessionmaker() as s:
        proc = PaymentProcessor(s, ctx.config, ctx.fx, ctx.prices)
        u = await s.get(User, user.id)
        res = await proc.manual_credit(out.transfer_id, u, Decimal("3.33"), staff.id)
        assert res.status == TransferStatus.MANUALLY_CREDITED and res.balance_after == Decimal("3.33")
        await s.commit()
    async with ctx.sessionmaker() as s:
        proc = PaymentProcessor(s, ctx.config, ctx.fx, ctx.prices)
        with pytest.raises(CreditError):
            await proc.manual_credit(out.transfer_id, await s.get(User, user.id), Decimal(1), staff.id)
        with pytest.raises(CreditError):
            await proc.manual_credit(99999, await s.get(User, user.id), Decimal(1), staff.id)
        assert not await proc.ignore(out.transfer_id, staff.id)
    out2 = await process(ctx, "trc20", trc("4.44", tx_id="tx-ign", block_time=utcnow()))
    async with ctx.sessionmaker() as s:
        proc = PaymentProcessor(s, ctx.config, ctx.fx, ctx.prices)
        assert await proc.ignore(out2.transfer_id, staff.id)
        await s.commit()
        assert (await s.get(ChainTransfer, out2.transfer_id)).status == TransferStatus.IGNORED


async def test_credit_verified_never_double_credits(ctx):
    async with ctx.sessionmaker() as s:
        staff = await create_user(s, OWNER_TG)
        user = await create_user(s, USER_TG)
    inv = await make_invoice(ctx, "trc20")
    tr = trc(str(inv.amount), tx_id="verified", block_time=utcnow())
    async with ctx.sessionmaker() as s:
        proc = PaymentProcessor(s, ctx.config, ctx.fx, ctx.prices)
        invoice = await s.get(Invoice, inv.id)
        res = await proc.credit_verified(tr, await s.get(User, user.id), inv.amount, staff.id, invoice)
        assert res.invoice_id == inv.id and await proc.existing_status(tr) == TransferStatus.MANUALLY_CREDITED
        await s.commit()
    # the watcher later sees the same transfer: duplicate, no second credit
    assert await process(ctx, "trc20", tr) is None
    async with ctx.sessionmaker() as s:
        proc = PaymentProcessor(s, ctx.config, ctx.fx, ctx.prices)
        with pytest.raises(CreditError):
            await proc.credit_verified(tr, await s.get(User, user.id), inv.amount, staff.id, None)
        assert (await s.get(User, user.id)).balance == inv.amount
