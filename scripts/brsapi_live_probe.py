"""Bounded, read-only BrsApi endpoint probe.

This command never writes to PostgreSQL and never prints API credentials or
payloads. It is intentionally capped by the caller's shared BrsApi budget.
Run with ``BRSAPI_ENABLED=true`` when a live check is explicitly desired.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

# Make ``python scripts/brsapi_live_probe.py`` behave like the other operator
# scripts when launched from the repository root.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from brsapi.client import BrsApiClient
from brsapi.config import BrsApiEndpoints as E


def _specs(symbol: str) -> list[tuple[str, Any, dict[str, str]]]:
    return [
        ("all_symbols", E.ALL_SYMBOLS, {"type": "1"}),
        ("index_1", E.INDEX, {"type": "1"}),
        ("index_2", E.INDEX, {"type": "2"}),
        ("options", E.OPTION, {}),
        ("ime_futures", E.IME_FUTURES, {}),
        ("ime_options", E.IME_OPTION, {}),
        ("ime_certificates", E.IME_CERTIFICATE, {}),
        ("ime_funds", E.IME_FUND, {}),
        ("ime_physical", E.IME_PHYSICAL, {}),
        ("nav_fund", E.NAV, {"l18": "اهرم"}),
        ("commodity", E.COMMODITY, {}),
        ("crypto", E.CRYPTOCURRENCY, {}),
        ("gold_coin", E.GOLD_COIN, {}),
        ("gold_currency", E.GOLD_CURRENCY, {}),
        ("gold_coin_history", E.GOLD_COIN_HISTORY, {}),
        ("currency", E.CURRENCY, {}),
        ("currency_history", E.CURRENCY_HISTORY, {}),
        ("gold_currency_pro_gold", E.GOLD_CURRENCY_PRO, {"section": "gold"}),
        ("gold_currency_pro_currency", E.GOLD_CURRENCY_PRO, {"section": "currency"}),
        ("gold_currency_pro_crypto", E.GOLD_CURRENCY_PRO, {"section": "cryptocurrency"}),
        ("codal", E.CODAL_ANNOUNCEMENT, {"page": "1"}),
        ("symbol_detail", E.SYMBOL_DETAIL, {"l18": symbol}),
        ("history_price", E.HISTORY_PRICE, {"l18": symbol, "type": "0"}),
        ("history_real_legal", E.HISTORY_REALLEGAL, {"l18": symbol, "type": "1"}),
        ("candlestick", E.CANDLESTICK, {"l18": symbol, "type": "3"}),
        ("shareholder", E.SHAREHOLDER, {"l18": symbol}),
        ("transaction", E.TRANSACTION, {"l18": symbol}),
    ]


async def run(
    symbol: str,
    *,
    start_index: int = 0,
    max_endpoints: int | None = None,
    per_endpoint_timeout: float = 20.0,
) -> list[dict[str, Any]]:
    client = BrsApiClient()
    await client.start()
    results: list[dict[str, Any]] = []
    try:
        specs = _specs(symbol)[start_index:]
        if max_endpoints is not None:
            specs = specs[:max_endpoints]
        for name, endpoint, params in specs:
            try:
                result = await asyncio.wait_for(
                    client.fetch(endpoint, params=params),
                    timeout=per_endpoint_timeout,
                )
            except asyncio.TimeoutError:
                result = None
            response = result.value if result is not None and result.success else None
            data = response.data if response else None
            row = {
                "endpoint": name,
                "success": bool(result.success) if result else False,
                "status": response.status_code if response else None,
                "empty": response.is_empty if response else None,
                "shape": type(data).__name__ if response else None,
                "count": len(data) if isinstance(data, (list, dict)) else None,
                "error": (result.error or "")[:160]
                if result and not result.success
                else ("timeout" if result is None else None),
            }
            results.append(row)
            print(json.dumps(row, ensure_ascii=False), flush=True)
    finally:
        await client.stop()
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Bounded read-only live BrsApi probe")
    parser.add_argument("--symbol", default="فملی")
    parser.add_argument("--max-endpoints", type=int, default=None)
    parser.add_argument("--start-index", type=int, default=0)
    parser.add_argument("--per-endpoint-timeout", type=float, default=20.0)
    args = parser.parse_args()
    print(
        json.dumps(
            asyncio.run(
                run(
                    args.symbol,
                    start_index=args.start_index,
                    max_endpoints=args.max_endpoints,
                    per_endpoint_timeout=args.per_endpoint_timeout,
                )
            ),
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
