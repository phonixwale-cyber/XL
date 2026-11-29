"""Decimal helpers. Money is never handled as float."""

from __future__ import annotations

from decimal import ROUND_DOWN, ROUND_UP, Decimal, InvalidOperation
from typing import Any

CENT = Decimal("0.01")
CURRENCY_SYMBOLS = {"USD": "$", "INR": "₹"}


def to_decimal(value: Any) -> Decimal | None:
    """Parse numbers that may arrive as int/str/float; empty values become None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        value = repr(value)
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    try:
        result = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    return result if result.is_finite() else None


def to_int(value: Any) -> int | None:
    dec = to_decimal(value)
    if dec is None:
        return None
    try:
        return int(dec)
    except (ValueError, OverflowError):
        return None


def round_up(value: Decimal, places: Decimal = CENT) -> Decimal:
    return value.quantize(places, rounding=ROUND_UP)


def round_down(value: Decimal, places: Decimal = CENT) -> Decimal:
    return value.quantize(places, rounding=ROUND_DOWN)


def trim(value: Decimal) -> str:
    """Decimal to string without exponent / trailing zeros (keeps at least 2 decimals)."""
    q = value.quantize(CENT) if value == value.quantize(CENT) else value.normalize()
    text = format(q, "f")
    if "." in text:
        whole, frac = text.split(".")
        frac = frac.rstrip("0")
        if len(frac) < 2:
            frac = frac.ljust(2, "0")
        text = f"{whole}.{frac}"
    return text


def fmt_money(value: Decimal, currency: str) -> str:
    symbol = CURRENCY_SYMBOLS.get(currency.upper())
    body = trim(value)
    if value < 0:
        return f"-{symbol}{body[1:]}" if symbol else f"{body} {currency}"
    return f"{symbol}{body}" if symbol else f"{body} {currency}"


def fmt_crypto(value: Decimal, places: int = 6) -> str:
    q = value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_DOWN).normalize()
    text = format(q, "f")
    return text
