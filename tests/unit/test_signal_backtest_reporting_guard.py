"""Regression tests for honest signal backtest reporting and simulation isolation."""

from contextlib import asynccontextmanager
from datetime import date
from unittest.mock import AsyncMock

import core.database as database
from services.signal_backtest_engine import SignalBacktestEngine, _signal_anchor


def test_persisted_signal_uses_its_generated_timestamp():
    assert _signal_anchor({"generated_at": "2024-05-01T10:00:00+00:00"}) == date(2024, 5, 1)


async def test_simulation_does_not_write_live_accuracy(monkeypatch):
    @asynccontextmanager
    async def session_factory():
        yield object()

    monkeypatch.setattr(database, "async_session_factory", session_factory, raising=False)
    engine = SignalBacktestEngine()
    bars = [{"date": "2026-12-02", "open": 100.0, "close": 105.0, "high": 106.0, "low": 99.0}]
    monkeypatch.setattr(engine, "_fetch_future_prices", AsyncMock(return_value=bars))
    persist = AsyncMock()
    monkeypatch.setattr(engine._tracker, "record_outcome", persist)
    result = await engine.backtest_signals(
        [{"symbol": "TEST", "market": "stock", "direction": "buy", "price": 100.0,
          "generated_at": "2026-12-01T10:00:00+00:00"}],
        days_forward=1,
    )
    assert result.success and result.value.total_signals == 1
    persist.assert_not_awaited()
