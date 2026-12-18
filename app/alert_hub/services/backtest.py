from __future__ import annotations

from typing import Any


async def get_backtest_summary(symbol: str) -> dict[str, Any]:
    """Report that this legacy assessment path lacks a verified backtest result."""
    return {
        "symbol": symbol,
        "bestStrategy": None,
        "winRate": None,
        "profitFactor": None,
        "maxDrawdown": None,
        "lookback": None,
        "status": "unverified",
        "notes": "No verified backtest evidence is available in this assessment path.",
    }
