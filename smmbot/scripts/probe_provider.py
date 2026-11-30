"""Probe the live smmfree API (read-only): balance + services.

Prints the currency, service count, every field name seen and the type/category
distribution, then saves redacted samples to tests/fixtures/ so the parser can be
checked against the real response shape.

Usage:  python -m scripts.probe_provider
        (in Docker: docker compose run --rm bot python -m scripts.probe_provider)
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import httpx

from app.config import load_settings
from app.provider.client import ProviderError, SmmFreeClient, parse_services

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
SAMPLE_SIZE = 25


def summarize(payload: Any) -> dict[str, Any]:
    rows = payload if isinstance(payload, list) else [v for v in payload.values() if isinstance(v, dict)]
    fields: Counter[str] = Counter()
    types: Counter[str] = Counter()
    categories: Counter[str] = Counter()
    for row in rows:
        if not isinstance(row, dict):
            continue
        fields.update(row.keys())
        types[str(row.get("type", "<missing>"))] += 1
        categories[str(row.get("category", "<missing>"))] += 1
    parsed, skipped = parse_services(payload)
    return {
        "rows": len(rows),
        "parsed": len(parsed),
        "skipped": skipped,
        "fields": dict(fields.most_common()),
        "types": dict(types.most_common()),
        "categories_top": dict(categories.most_common(40)),
        "category_count": len(categories),
    }


async def main() -> int:
    settings = load_settings()
    if settings.smmfree_api_key is None:
        print("SMMFREE_API_KEY is not set in .env — nothing to probe.")
        return 1
    async with httpx.AsyncClient() as http:
        client = SmmFreeClient(settings.smmfree_api_url, settings.smmfree_api_key.get_secret_value(), http=http)
        try:
            balance = await client.balance()
            print(f"Balance: {balance.balance} {balance.currency or '(no currency field)'}")
            payload = await client.services_raw()
        except ProviderError as exc:
            print(f"Provider error: {type(exc).__name__}: {exc}")
            return 1

    info = summarize(payload)
    print(f"Services: {info['rows']} rows, {info['parsed']} parsed, {info['skipped']} skipped")
    print("Field names seen (count):")
    for name, count in info["fields"].items():
        print(f"  {name}: {count}")
    print("Type distribution:")
    for name, count in info["types"].items():
        print(f"  {name}: {count}")
    print(f"Categories: {info['category_count']} distinct; top:")
    for name, count in list(info["categories_top"].items())[:20]:
        print(f"  {name}: {count}")

    FIXTURES.mkdir(parents=True, exist_ok=True)
    rows = payload if isinstance(payload, list) else list(payload.values())
    (FIXTURES / "provider_services_live_sample.json").write_text(json.dumps(rows[:SAMPLE_SIZE], indent=2))
    (FIXTURES / "provider_balance_live_sample.json").write_text(
        json.dumps({"balance": "<redacted>", "currency": balance.currency}, indent=2)
    )
    (FIXTURES / "provider_probe_summary.json").write_text(json.dumps(info, indent=2))
    print(f"Saved samples to {FIXTURES}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
