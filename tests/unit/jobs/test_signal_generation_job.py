from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from jobs.definitions.signal_jobs import SignalGenerationJob
from jobs.job_context import JobContext


def _context(**params) -> JobContext:
    return JobContext(
        job_id="signal-generation-test",
        job_name="SignalGenerationJob",
        params=params,
    )


@pytest.mark.asyncio
async def test_signal_generation_does_not_globally_skip_mixed_stock_universe() -> None:
    report = SimpleNamespace(
        signals=[], generation_reports=[], generated_at="2026-12-06T14:00:00+03:30",
    )
    orchestrator_instance = SimpleNamespace(generate=AsyncMock(return_value=report))

    with (
        patch("jobs.market_hours.tehran_market_open_for_decision", return_value=False),
        patch(
            "services.quant_signal_orchestrator.QuantSignalOrchestrator",
            return_value=orchestrator_instance,
        ),
    ):
        result = await SignalGenerationJob().execute(_context(market="stock"))

    assert result.success is True
    orchestrator_instance.generate.assert_awaited_once()


@pytest.mark.asyncio
async def test_signal_generation_runs_all_timeframes_during_market() -> None:
    report = SimpleNamespace(
        signals=[
            SimpleNamespace(timeframe="daily", direction="buy"),
            SimpleNamespace(timeframe="weekly", direction="sell"),
            SimpleNamespace(timeframe="monthly", direction="hold"),
        ],
        generation_reports=[{"market": "stock", "success": True}],
        summary={"total_signals": 3},
        generated_at="2026-12-05T09:02:00+03:30",
    )
    orchestrator_instance = SimpleNamespace(generate=AsyncMock(return_value=report))

    with (
        patch("jobs.market_hours.tehran_market_open_for_decision", return_value=True),
        patch(
            "services.quant_signal_orchestrator.QuantSignalOrchestrator",
            return_value=orchestrator_instance,
        ),
    ):
        result = await SignalGenerationJob().execute(_context(market="stock"))

    assert result.success is True
    assert result.data["generated"] == 3
    assert result.data["timeframes"] == ["daily", "weekly", "monthly"]
    orchestrator_instance.generate.assert_awaited_once()
    assert orchestrator_instance.generate.await_args.kwargs["timeframe_filter"] == "all"


@pytest.mark.asyncio
async def test_unknown_market_status_is_resolved_per_instrument() -> None:
    report = SimpleNamespace(
        signals=[], generation_reports=[], generated_at="2026-12-06T14:00:00+03:30",
    )
    orchestrator_instance = SimpleNamespace(generate=AsyncMock(return_value=report))

    with (
        patch("jobs.market_hours.tehran_market_open_for_decision", return_value=None),
        patch(
            "services.quant_signal_orchestrator.QuantSignalOrchestrator",
            return_value=orchestrator_instance,
        ),
    ):
        result = await SignalGenerationJob().execute(_context(market="stock"))

    assert result.success is True
    orchestrator_instance.generate.assert_awaited_once()


@pytest.mark.asyncio
async def test_all_markets_does_not_block_non_tse_generation_when_tse_is_closed() -> None:
    """A TSE close must not suppress independent gold/commodity/crypto paths."""
    report = SimpleNamespace(
        signals=[SimpleNamespace(timeframe="daily", direction="hold", market="gold")],
        generation_reports=[{"market": "gold", "success": True}],
        generated_at="2026-12-05T14:02:00+03:30",
    )
    orchestrator_instance = SimpleNamespace(generate=AsyncMock(return_value=report))

    with (
        patch("jobs.market_hours.tehran_market_open_for_decision", return_value=False),
        patch(
            "services.quant_signal_orchestrator.QuantSignalOrchestrator",
            return_value=orchestrator_instance,
        ),
    ):
        result = await SignalGenerationJob().execute(_context(market="all"))

    assert result.success is True
    orchestrator_instance.generate.assert_awaited_once()


@pytest.mark.asyncio
async def test_signal_generation_timeout_fails_closed() -> None:
    async def slow_generate(**_kwargs):
        await asyncio.sleep(1.0)

    orchestrator_instance = SimpleNamespace(
        generate=AsyncMock(side_effect=slow_generate),
    )

    with (
        patch("jobs.definitions.signal_jobs.settings.signal_generation_timeout_seconds", 0.01),
        patch(
            "services.quant_signal_orchestrator.QuantSignalOrchestrator",
            return_value=orchestrator_instance,
        ),
    ):
        result = await SignalGenerationJob().execute(_context())

    assert result.success is False
    assert "timed out" in (result.error or "")
