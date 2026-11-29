from __future__ import annotations

import logging
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.config import format_validation_error, load_settings
from app.logging_setup import RedactingFilter, setup_logging
from app.payments.addresses import (
    evm_address_from_topic,
    evm_topic_address,
    is_valid_evm_address,
    is_valid_tron_address,
    parse_ton_address,
    ton_hash_bytes,
    ton_normalize,
    ton_same_address,
    ton_to_friendly,
    tron_from_hex,
    tron_to_hex,
)
from app.utils.money import fmt_crypto, fmt_money, round_down, round_up, to_decimal, to_int, trim
from app.utils.text import esc, split_message, truncate, validate_link
from app.utils.timeutil import fmt_age, fmt_dt, local_day_bounds
from tests.conftest import TON_ADDR, TRC20_ADDR, make_settings


def test_settings_parse_lists_and_urls():
    s = make_settings(owner_ids="1, 2;3", bsc_rpc_urls="https://a.test, https://b.test")
    assert s.owner_ids == [1, 2, 3]
    assert s.bsc_rpc_urls == ["https://a.test", "https://b.test"]
    assert s.database_url.startswith("postgresql+asyncpg://")
    assert s.trc20_configured and s.bep20_configured and s.ton_configured
    assert s.is_owner(1) and not s.is_owner(9)
    assert "test-provider-key" in s.secret_values()


def test_settings_db_url_normalized():
    s = make_settings(database_url="postgres://u:secretpw@h:5432/d")
    assert s.database_url == "postgresql+asyncpg://u:secretpw@h:5432/d"
    assert "secretpw" in s.secret_values()


def test_settings_empty_optional_become_none():
    s = make_settings(trc20_address="", trongrid_api_key="", staff_chat_id="")
    assert s.trc20_address is None and not s.trc20_configured and s.staff_chat_id is None


@pytest.mark.parametrize(
    ("field", "value", "fragment"),
    [
        ("bot_token", "bad", "BOT_TOKEN"),
        ("owner_ids", "abc", "OWNER_IDS"),
        ("owner_ids", "-5", "OWNER_IDS"),
        ("database_url", "mysql://x", "DATABASE_URL"),
        ("redis_url", "http://x", "REDIS_URL"),
        ("shop_currency", "EUR", "SHOP_CURRENCY"),
        ("timezone", "Mars/Base", "TIMEZONE"),
        ("trc20_address", "Tnotvalid", "TRC20_ADDRESS"),
        ("bep20_address", "0x123", "BEP20_ADDRESS"),
        ("ton_address", "nope", "TON_ADDRESS"),
        ("bsc_rpc_urls", "ftp://x", "BSC_RPC_URLS"),
        ("min_deposit", "0", "MIN_DEPOSIT"),
        ("invoice_expiry_minutes", "1", "INVOICE_EXPIRY_MINUTES"),
        ("default_margin_percent", "-1", "DEFAULT_MARGIN_PERCENT"),
        ("bsc_confirmations", "0", "BSC_CONFIRMATIONS"),
        ("bsc_log_block_range", "1", "BSC_LOG_BLOCK_RANGE"),
        ("log_level", "LOUD", "LOG_LEVEL"),
        ("smmfree_api_url", "smmfree.com", "SMMFREE_API_URL"),
    ],
)
def test_settings_errors_name_the_variable(field, value, fragment):
    with pytest.raises(ValidationError) as exc:
        make_settings(**{field: value})
    text = format_validation_error(exc.value)
    assert fragment in text
    assert "test-provider-key" not in text


def test_missing_required_message(monkeypatch, capsys):
    for var in ("BOT_TOKEN", "OWNER_IDS", "DATABASE_URL", "REDIS_URL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir("/tmp")
    with pytest.raises(SystemExit) as exc:
        load_settings()
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "BOT_TOKEN: is required but missing" in err
    assert "OWNER_IDS" in err and "DATABASE_URL" in err and "REDIS_URL" in err


def test_tron_addresses():
    assert tron_from_hex("41a614f803b6fd780986a42c78ec9c7f77e6ded13c") == "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
    assert tron_to_hex("TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t") == "41a614f803b6fd780986a42c78ec9c7f77e6ded13c"
    assert tron_from_hex("a614f803b6fd780986a42c78ec9c7f77e6ded13c") == "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
    assert is_valid_tron_address(TRC20_ADDR)
    assert not is_valid_tron_address(TRC20_ADDR[:-1] + ("A" if TRC20_ADDR[-1] != "A" else "B"))
    assert not is_valid_tron_address("T0O")
    with pytest.raises(ValueError):
        tron_from_hex("1234")


def test_evm_helpers():
    assert is_valid_evm_address("0x" + "a" * 40)
    assert not is_valid_evm_address("0x" + "g" * 40)
    topic = evm_topic_address("0xABCDEF0000000000000000000000000000000001")
    assert len(topic) == 66 and topic.endswith("abcdef0000000000000000000000000000000001")
    assert evm_address_from_topic(topic) == "0xabcdef0000000000000000000000000000000001"


def test_ton_address_normalization():
    raw = ton_normalize(TON_ADDR)
    assert raw == "0:" + "6f" * 32
    bounceable = ton_to_friendly(raw, bounceable=True)
    assert bounceable.startswith("EQ")
    assert ton_same_address(bounceable, TON_ADDR)
    assert ton_same_address(raw, TON_ADDR)
    assert not ton_same_address("0:" + "00" * 32, TON_ADDR)
    assert not ton_same_address(None, TON_ADDR)
    assert not ton_same_address("garbage", TON_ADDR)
    assert parse_ton_address("-1:" + "ab" * 32)[0] == -1
    testnet = ton_to_friendly(raw, testnet=True)
    assert ton_same_address(testnet, raw)
    with pytest.raises(ValueError):
        parse_ton_address(TON_ADDR[:-1] + ("A" if TON_ADDR[-1] != "A" else "B"))
    with pytest.raises(ValueError):
        parse_ton_address("!" * 48)


def test_ton_hash_bytes_forms():
    raw = bytes(range(32))
    import base64

    assert ton_hash_bytes(raw.hex()) == raw
    assert ton_hash_bytes(base64.b64encode(raw).decode()) == raw
    assert ton_hash_bytes(base64.urlsafe_b64encode(raw).decode().rstrip("=")) == raw
    assert ton_hash_bytes("zz") is None
    assert ton_hash_bytes("!!!") is None


def test_money_helpers():
    assert to_decimal("1,234.50") == Decimal("1234.50")
    assert to_decimal("") is None and to_decimal(None) is None and to_decimal(True) is None
    assert to_decimal(1.1) == Decimal("1.1")
    assert to_decimal("abc") is None and to_decimal("NaN") is None
    assert to_decimal(Decimal("Infinity")) is None
    assert to_int("42") == 42 and to_int("4.9") == 4 and to_int("") is None
    assert round_up(Decimal("1.001")) == Decimal("1.01")
    assert round_down(Decimal("1.019")) == Decimal("1.01")
    assert fmt_money(Decimal("5"), "USD") == "$5.00"
    assert fmt_money(Decimal("0.0018"), "USD") == "$0.0018"
    assert fmt_money(Decimal("-2.5"), "INR") == "-₹2.50"
    assert fmt_money(Decimal("3"), "EUR") == "3.00 EUR"
    assert fmt_money(Decimal("-3"), "EUR") == "-3.00 EUR"
    assert trim(Decimal("10.500000")) == "10.50"
    assert fmt_crypto(Decimal("10.370000")) == "10.37"
    assert fmt_crypto(Decimal("1.1234567"), 6) == "1.123456"


def test_text_helpers():
    assert esc("<b>&") == "&lt;b&gt;&amp;"
    assert esc(None) == ""
    assert truncate("abcdef", 4) == "abc…"
    chunks = split_message("line\n" * 2000, 100)
    assert all(len(c) <= 100 for c in chunks)
    long_line = split_message("x" * 250, 100)
    assert [len(c) for c in long_line] == [100, 100, 50]
    assert validate_link("https://instagram.com/user")
    assert validate_link("t.me/channel")
    assert validate_link("https://t.me/channel/5")
    assert validate_link("@username")
    assert not validate_link("has space.com")
    assert not validate_link("ftp://x.com")
    assert not validate_link("https://" + "a" * 500)
    assert not validate_link("")
    assert not validate_link("justtext")


def test_time_helpers(config):
    from datetime import UTC, datetime, timedelta

    assert fmt_dt(None, config.tz) == "—"
    dt = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    assert fmt_dt(dt, config.tz) == "01 Jan 2026 05:30"
    assert "IST" in fmt_dt(dt.replace(tzinfo=None), config.tz, with_tz=True)
    assert fmt_age(timedelta(seconds=5)) == "5s"
    assert fmt_age(timedelta(minutes=5)) == "5m"
    assert fmt_age(timedelta(hours=5, minutes=3)) == "5h 3m"
    assert fmt_age(timedelta(days=3, hours=2)) == "3d 2h"
    start, end = local_day_bounds(config.tz, 0, now=dt)
    assert end - start == timedelta(days=1)
    assert start.astimezone(config.tz).hour == 0


def test_redacting_filter(tmp_path):
    flt = RedactingFilter(["supersecretkey"])
    record = logging.LogRecord(
        "x", logging.INFO, "f", 1, "key=%s token=123456789:%s", ("supersecretkey", "A" * 35), None
    )
    flt.filter(record)
    msg = record.getMessage()
    assert "supersecretkey" not in msg and "AAAA" not in msg and "***" in msg
    try:
        raise RuntimeError("boom supersecretkey")
    except RuntimeError:
        import sys

        rec2 = logging.LogRecord("x", logging.ERROR, "f", 1, "err", None, sys.exc_info())
    flt.filter(rec2)
    assert "supersecretkey" not in (rec2.exc_text or "")
    red = setup_logging("INFO", str(tmp_path / "logs"), ["supersecretkey"])
    assert isinstance(red, RedactingFilter)
    assert (tmp_path / "logs").exists()
    setup_logging("INFO", "/proc/forbidden/dir", [])
