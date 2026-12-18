"""API boundary tests for the closed-candle signal lifecycle."""

from __future__ import annotations

import pytest

from apps.api.endpoints import multi_market_signals as endpoint


@pytest.mark.asyncio
async def test_multi_market_endpoint_downgrades_unconfirmed_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_cached_report(key, factory):
        return (
            {
                "signals": [
                    {
                        "symbol": "فولاد",
                        "market": "stock",
                        "timeframe": "daily",
                        "direction": "buy",
                        "confidence": 0.9,
                        "boosted_score": 90,
                        "decision_verdict": "release",
                        "decision_grade": "A",
                        "bar_confirmed": False,
                    }
                ],
                "summary": {},
            },
            None,
        )

    monkeypatch.setattr(endpoint, "_get_cached_report", fake_cached_report)

    response = await endpoint.get_multi_market_signals(
        timeframe="all",
        market="all",
        signal="all",
        sort_by="boosted_score",
        min_confidence=0.0,
        min_strength=0.0,
        limit=10,
    )

    signal = response.data["signals"][0]
    assert signal["confirmation_status"] == "pending"
    assert signal["is_actionable"] is False
    assert signal["decision_verdict"] == "pending_confirmation"
    assert signal["decision_grade"] == "PENDING"

