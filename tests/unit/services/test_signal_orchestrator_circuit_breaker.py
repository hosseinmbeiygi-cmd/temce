from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest

from services.signal_circuit_breaker import BreakerState


def _open_breaker() -> BreakerState:
    return BreakerState(
        tripped=True,
        accuracy_pct=31.5,
        sample_size=40,
        window_days=3,
        threshold_pct=50.0,
        reason="rolling_3d_accuracy 31.5% < 50.0%; weakest market: stock (31.5%)",
        evaluated_at=datetime.now(UTC),
        per_market={"stock": 31.5},
    )


@pytest.mark.asyncio
async def test_generate_halts_before_signal_engine_when_accuracy_breaker_is_open() -> None:
    from services.quant_signal_orchestrator import QuantSignalOrchestrator

    orchestrator = QuantSignalOrchestrator()
    with (
        patch.object(orchestrator, "_ensure_db_tables", new=AsyncMock()),
        patch(
            "services.signal_circuit_breaker.evaluate_cached",
            new=AsyncMock(return_value=_open_breaker()),
        ),
        patch(
            "services.multi_market_signal_engine.MultiMarketSignalEngine.generate_all",
            new=AsyncMock(),
        ) as generate_all,
    ):
        report = await orchestrator.generate(limit=1)

    generate_all.assert_not_awaited()
    assert report.signals == []
    assert report.summary["circuit_breaker"]["tripped"] is True
    assert report.summary["circuit_breaker"]["sample_size"] == 40
    assert "31.5%" in report.summary["circuit_breaker"]["reason"]


@pytest.mark.asyncio
async def test_generate_fails_closed_when_accuracy_breaker_cannot_be_evaluated() -> None:
    from services.quant_signal_orchestrator import QuantSignalOrchestrator

    orchestrator = QuantSignalOrchestrator()
    with (
        patch.object(orchestrator, "_ensure_db_tables", new=AsyncMock()),
        patch(
            "services.signal_circuit_breaker.evaluate_cached",
            new=AsyncMock(side_effect=RuntimeError("accuracy table unavailable")),
        ),
        patch(
            "services.multi_market_signal_engine.MultiMarketSignalEngine.generate_all",
            new=AsyncMock(),
        ) as generate_all,
    ):
        report = await orchestrator.generate(limit=1)

    generate_all.assert_not_awaited()
    assert report.signals == []
    assert report.summary["circuit_breaker"]["tripped"] is True
    assert report.summary["circuit_breaker"]["reason"] == "evaluation_failed"
