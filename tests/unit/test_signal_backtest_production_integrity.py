from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
from unittest.mock import AsyncMock

import pytest

import core.database as database
import services.signal_insights_execution as execution
from core.result import Result
from services.signal_backtest_engine import BacktestResult, SignalBacktestEngine, _signal_anchor

BASE_SIGNAL = {"symbol": "TEST", "market": "stock", "direction": "buy", "price": 100,
               "generated_at": "2026-01-01T10:00:00+00:00", "stop_loss": "95", "targets": "110 | 120"}


def _row(i, *, open_=100, high=105, low=97, close=103):
    return {"date": f"2026-01-{i:02}", "open": open_, "high": high, "low": low, "close": close}


@pytest.fixture
def engine(monkeypatch):
    @asynccontextmanager
    async def factory():
        yield object()

    monkeypatch.setattr(database, "async_session_factory", factory)
    return SignalBacktestEngine()


async def _run(engine, monkeypatch, rows, *, signal=BASE_SIGNAL, horizon=2):
    monkeypatch.setattr(engine, "_fetch_future_prices", AsyncMock(return_value=rows))
    result = await engine.backtest_signals([signal], days_forward=horizon)
    assert result.success
    return result.value


@pytest.mark.asyncio
async def test_stops_before_later_target_and_costs_use_fill_prices(engine, monkeypatch):
    result = await _run(engine, monkeypatch, [
        _row(2, low=93), _row(3, open_=110, high=120, low=108, close=115),
    ])
    trade = result.trades[0]
    assert trade["exit_reason"] == "stop"
    assert trade["exit_price"] == 95
    assert trade["exit_date"] == "2026-01-02"
    assert trade["gross_return_pct"] == -5
    assert trade["return_pct"] < -5
    assert trade["hit_target1"] is False
    assert trade["stopped_out"] is True
    assert result.to_dict()["max_drawdown_pct"] is None
    assert result.to_dict()["sharpe"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("exit_bar", "reason", "price"), [
    (_row(3, open_=93, low=92, high=120), "stop_gap", 93),
    (_row(3, high=115, low=90), "ambiguous_stop_first", 95),
    (_row(3, open_=112, low=90, high=117), "target_gap_conservative", 110),
])
async def test_chronological_exit_orders(engine, monkeypatch, exit_bar, reason, price):
    result = await _run(engine, monkeypatch, [_row(2), exit_bar])
    assert result.trades[0]["exit_reason"] == reason
    assert result.trades[0]["exit_price"] == price


@pytest.mark.asyncio
@pytest.mark.parametrize(("rows", "reason"), [
    ([_row(2, low=93)], "incomplete_horizon"),
    ([_row(2), _row(3, low=None)], "invalid_or_duplicate_bars"),
    ([_row(2), _row(2)], "invalid_or_duplicate_bars"),
    ([_row(2, low=94, open_=94), _row(3)], "entry_outside_exit_bracket"),
])
async def test_missing_invalid_or_already_breached_entry_is_not_a_trade(engine, monkeypatch, rows, reason):
    result = await _run(engine, monkeypatch, rows)
    assert result.total_signals == 0
    assert result.skipped == {reason: 1}


def test_missing_anchor_not_fabricated_and_utc_rollover_uses_market_day():
    assert _signal_anchor({}) is None
    assert _signal_anchor({"generated_at": "2026-01-01T21:40:00Z"}).isoformat() == "2026-01-02"
    assert _signal_anchor({"market": "crypto", "generated_at": "2026-01-01T21:40:00Z"}).isoformat() == "2026-01-01"


@pytest.mark.asyncio
async def test_report_reads_preexisting_signals_and_distinguishes_tested(monkeypatch):
    sample = [BASE_SIGNAL, BASE_SIGNAL]
    route = AsyncMock(return_value=sample)
    monkeypatch.setattr(execution, "_load_backtest_snapshots", route)
    audit = AsyncMock(return_value=Result.ok(BacktestResult()))
    monkeypatch.setattr(SignalBacktestEngine, "backtest_signals", audit)
    report = await execution.run_signal_backtest({"market": "stock"})
    assert report["signals_generated"] == 0
    assert report["signals_selected"] == report["signals_not_evaluated"] == 2
    assert report["signals_tested"] == report["total_signals"] == 0
    assert "evaluable" in report["note"]
    assert audit.await_args.kwargs["signals"] is sample


@pytest.mark.asyncio
async def test_public_snapshot_loader_scopes_and_checks_closed_before_ingestion(monkeypatch):
    class Session:
        async def execute(self, query, params):
            sql = str(query)
            assert "p.user_id IS NULL" in sql and "(to_jsonb(p)->>'tenant_id') IS NULL" in sql
            assert params["market"] == "stock"
            base = ("id", "TEST", "stock", "scanner", "buy", "daily", datetime(2026, 1, 2, 10, 0))
            return type("Response", (), {"fetchall": lambda self: [
                (*base, {"bar_confirmed": True, "bar_close_at": "2026-01-02T09:00:00Z",
                         "execution_status": "tradable", "generated_at": "2025-01-02"}),
                (*base, {"bar_confirmed": True, "bar_close_at": "2026-01-02T10:01:00Z",
                         "execution_status": "tradable"}),
            ]})()

    @asynccontextmanager
    async def factory():
        yield Session()

    monkeypatch.setattr(database, "async_session_factory", factory)
    snapshots = await execution._load_backtest_snapshots("stock", "all", 4, 30)
    assert len(snapshots) == 1
    assert snapshots[0]["generated_at"].isoformat() == "2026-01-02T10:00:00+00:00"

@pytest.mark.asyncio
async def test_entry_range_and_inconsistent_security_identity(engine, monkeypatch):
    bound = {**BASE_SIGNAL, "entry_low": 101, "entry_high": 102}
    result = await _run(engine, monkeypatch, [_row(2), _row(3)], signal=bound)
    assert result.skipped == {"entry_outside_signal_range": 1}

    rows = [dict(_row(2), ins_id="123"), dict(_row(3), ins_id="124")]
    result = await _run(engine, monkeypatch, rows)
    assert result.skipped == {"invalid_or_duplicate_bars": 1}


@pytest.mark.asyncio
async def test_fetch_preserves_null_ohlc_and_ambiguous_horizon_boundary(engine):
    class Session:
        async def execute(self, query, params):
            assert params["days"] == 2
            assert "price_close > 0" not in str(query)
            return type("Response", (), {"fetchall": lambda self: [
                ("2026-01-02", None, 110, 97, 103, 123),
                ("2026-01-02", 101, 111, 97, 104, 124),
            ]})()

    result = await engine._fetch_future_prices(
        Session(), "TEST", "stock", 123, 1, from_date=datetime(2026, 1, 1).date()
    )
    assert result[0]["open"] is None
    assert len(result) == 2
