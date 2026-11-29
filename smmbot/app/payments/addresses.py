"""Address helpers for TRON (base58check), EVM/BSC (hex) and TON (raw / user-friendly)."""

from __future__ import annotations

import base64
import binascii
import hashlib
import re

_B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_B58_INDEX = {c: i for i, c in enumerate(_B58_ALPHABET)}
_EVM_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
_TON_RAW_RE = re.compile(r"^(-?\d+):([0-9a-fA-F]{64})$")


# ---------------------------------------------------------------- TRON
def _b58decode(value: str) -> bytes:
    num = 0
    for ch in value:
        if ch not in _B58_INDEX:
            raise ValueError("invalid base58 character")
        num = num * 58 + _B58_INDEX[ch]
    raw = num.to_bytes((num.bit_length() + 7) // 8, "big") if num else b""
    pad = len(value) - len(value.lstrip("1"))
    return b"\x00" * pad + raw


def _b58encode(data: bytes) -> str:
    num = int.from_bytes(data, "big")
    out = ""
    while num > 0:
        num, rem = divmod(num, 58)
        out = _B58_ALPHABET[rem] + out
    pad = len(data) - len(data.lstrip(b"\x00"))
    return "1" * pad + out


def _checksum(payload: bytes) -> bytes:
    return hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]


def tron_to_hex(address: str) -> str:
    """Base58 TRON address -> 21-byte hex string starting with '41'."""
    raw = _b58decode(address)
    if len(raw) != 25:
        raise ValueError("invalid TRON address length")
    payload, check = raw[:21], raw[21:]
    if _checksum(payload) != check:
        raise ValueError("invalid TRON address checksum")
    if payload[0] != 0x41:
        raise ValueError("not a TRON mainnet address")
    return payload.hex()


def tron_from_hex(hex_address: str) -> str:
    """Hex address (with or without 41/0x prefix, 20 or 21 bytes) -> base58."""
    h = hex_address.lower().removeprefix("0x")
    if len(h) == 40:
        h = "41" + h
    if len(h) != 42 or not h.startswith("41"):
        raise ValueError("invalid TRON hex address")
    payload = bytes.fromhex(h)
    return _b58encode(payload + _checksum(payload))


def is_valid_tron_address(address: str) -> bool:
    if not address or not address.startswith("T") or len(address) != 34:
        return False
    try:
        tron_to_hex(address)
    except ValueError:
        return False
    return True


# ---------------------------------------------------------------- EVM / BSC
def is_valid_evm_address(address: str) -> bool:
    return bool(address) and bool(_EVM_RE.match(address))


def evm_normalize(address: str) -> str:
    return address.lower()


def evm_topic_address(address: str) -> str:
    """Left-pad a 20-byte address to a 32-byte topic."""
    return "0x" + address.lower().removeprefix("0x").rjust(64, "0")


def evm_address_from_topic(topic: str) -> str:
    return "0x" + topic.lower().removeprefix("0x")[-40:]


# ---------------------------------------------------------------- TON
def _crc16_xmodem(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else (crc << 1)
            crc &= 0xFFFF
    return crc


def parse_ton_address(address: str) -> tuple[int, bytes]:
    """Parse raw (`0:abcd...`) or user-friendly (EQ.../UQ...) TON address into (workchain, hash)."""
    address = address.strip()
    m = _TON_RAW_RE.match(address)
    if m:
        return int(m.group(1)), bytes.fromhex(m.group(2))
    if len(address) != 48:
        raise ValueError("invalid TON address length")
    normalized = address.replace("-", "+").replace("_", "/")
    try:
        raw = base64.b64decode(normalized, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("invalid TON address encoding") from exc
    if len(raw) != 36:
        raise ValueError("invalid TON address payload")
    flags, wc_byte, hash_part, crc = raw[0], raw[1], raw[2:34], raw[34:]
    if _crc16_xmodem(raw[:34]).to_bytes(2, "big") != crc:
        raise ValueError("invalid TON address checksum")
    if flags not in (0x11, 0x51, 0x91, 0xD1):
        raise ValueError("invalid TON address flags")
    workchain = wc_byte - 256 if wc_byte > 127 else wc_byte
    return workchain, hash_part


def ton_normalize(address: str) -> str:
    """Canonical raw form `wc:hex` (lowercase). Raises ValueError on invalid input."""
    wc, h = parse_ton_address(address)
    return f"{wc}:{h.hex()}"


def ton_same_address(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    try:
        return ton_normalize(a) == ton_normalize(b)
    except ValueError:
        return False


def ton_to_friendly(address: str, *, bounceable: bool = False, testnet: bool = False) -> str:
    wc, h = parse_ton_address(address)
    flags = 0x11 if bounceable else 0x51
    if testnet:
        flags |= 0x80
    payload = bytes([flags, wc & 0xFF]) + h
    crc = _crc16_xmodem(payload).to_bytes(2, "big")
    return base64.urlsafe_b64encode(payload + crc).decode()


def ton_hash_bytes(tx_hash: str) -> bytes | None:
    """Accept a TON tx hash in hex, base64 or base64url form and return raw bytes."""
    value = tx_hash.strip()
    if re.fullmatch(r"[0-9a-fA-F]{64}", value):
        return bytes.fromhex(value)
    try:
        padded = value.replace("-", "+").replace("_", "/")
        padded += "=" * (-len(padded) % 4)
        raw = base64.b64decode(padded, validate=True)
    except (binascii.Error, ValueError):
        return None
    return raw if len(raw) == 32 else None
