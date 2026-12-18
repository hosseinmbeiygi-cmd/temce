from __future__ import annotations

from typing import Any


async def get_ml_prediction(symbol: str) -> dict[str, Any]:
    """Report that this legacy assessment path lacks a verified ML prediction."""
    return {
        "symbol": symbol,
        "direction": None,
        "horizon": None,
        "confidence": None,
        "technicalHealthScore": None,
        "status": "unverified",
        "notes": "No verified ML evidence is available in this assessment path.",
    }
