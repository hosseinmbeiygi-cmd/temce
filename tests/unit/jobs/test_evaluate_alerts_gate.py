"""Regression tests for per-instrument alert session gating.

Equity alerts remain closed outside the continuous TSE session, while fund
alerts may use an explicit afternoon fund session. Unknown clock/calendar
state remains fail-closed before database access.
"""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from brsapi.fund_nav_schedule import FundNavSession
from jobs.definitions.alert_jobs import (
    EvaluateAlertsJob,
    _alert_instrument_session_open,
    _normalise_alert_market,
)
from jobs.job_context import JobContext


def _ctx() -> JobContext:
    return JobContext(job_id="job_gate_test", job_name="EvaluateAlertsJob", params={})


def test_normalise_alert_market_keeps_global_commodity_source_distinct():
    assert _normalise_alert_market("commodity") == "commodity"
    assert _normalise_alert_market("commodities") == "commodity"
    assert _normalise_alert_market("fund") == "stock"
    assert _normalise_alert_market(None) == "stock"


def test_fixed_income_fund_alert_can_run_after_equity_close():
    assert _alert_instrument_session_open(
        "اهرم",
        market="stock",
        now=datetime(2026, 12, 6, 14, 0),
        equity_market_open=False,
        fund_symbols={"اهرم"},
        fund_sessions={"اهرم": FundNavSession(time(12, 30), time(18, 0))},
    ) is True


def test_equity_alert_stays_closed_after_equity_close():
    assert _alert_instrument_session_open(
        "فولاد",
        market="stock",
        now=datetime(2026, 12, 6, 14, 0),
        equity_market_open=False,
        fund_symbols=set(),
        fund_sessions={},
    ) is False


@pytest.mark.asyncio
async def test_market_closed_pass_is_skipped():
    with patch("jobs.market_hours.tehran_market_open_for_decision", return_value=False):
        result = await EvaluateAlertsJob().execute(_ctx())
    assert not result.success and not result.skipped
    assert "Database not available" in result.error
    assert result.data == {}  # nothing was evaluated


@pytest.mark.asyncio
async def test_market_hours_unknown_is_fail_closed_before_database_access():
    """A timezone/calendar failure must not turn into alert evaluation."""
    with patch("jobs.market_hours._now_tehran", side_effect=RuntimeError("tz unavailable")), \
         patch("core.database.async_session_factory", None):
        result = await EvaluateAlertsJob().execute(_ctx())

    assert result.skipped and not result.success
    assert "market session unavailable" in result.message
    assert result.data == {}


@pytest.mark.asyncio
async def test_market_open_still_requires_database():
    """When the gate is open, the pre-existing behaviour stands: no DB → failure."""
    with patch("jobs.market_hours.tehran_market_open_for_decision", return_value=True), \
         patch("core.database.async_session_factory", None):
        result = await EvaluateAlertsJob().execute(_ctx())
    assert not result.success
    assert "Database not available" in result.error


@pytest.mark.asyncio
async def test_alert_queries_require_fresh_quotes_and_use_the_correct_time_zone():
    now = datetime(2026, 12, 6, 10, 0, tzinfo=timezone(timedelta(hours=3.5)))
    session = MagicMock()
    alerts = MagicMock()
    alerts.scalars.return_value.all.return_value = [
        SimpleNamespace(symbol="TSETEST", market="stock", condition={"field": "price"}),
        SimpleNamespace(symbol="XAUUSD", market="commodity", condition={"field": "price"}),
    ]
    no_rows = MagicMock()
    no_rows.fetchall.return_value = []
    stock_rows = MagicMock()
    stock_rows.fetchall.return_value = [
        SimpleNamespace(symbol="TSETEST", instrument_id="equity-id", price_last=100, trade_volume=50),
    ]
    commodity_rows = MagicMock()
    commodity_rows.fetchall.return_value = [
        SimpleNamespace(symbol="XAUUSD", instrument_id="commodity-id", price=2000),
    ]
    session.execute = AsyncMock(side_effect=[alerts, no_rows, no_rows, no_rows, stock_rows, commodity_rows])
    session.commit = AsyncMock()
    factory = MagicMock()
    factory.return_value.__aenter__.return_value = session

    with patch("jobs.market_hours._now_tehran", return_value=now), \
         patch("jobs.market_hours.tehran_market_open_for_decision", return_value=True), \
         patch("brsapi.fund_nav_schedule.load_fund_nav_sessions", return_value={}), \
         patch("core.database.async_session_factory", factory), \
         patch("services.alert_service.AlertService.evaluate_and_trigger", new=AsyncMock(return_value=[])) as trigger:
        result = await EvaluateAlertsJob().execute(_ctx())

    assert result.success, result.error
    assert result.data["evaluated"] == 2
    trigger.assert_any_await("equity-id", "TSETEST", "price", 100.0, market="stock")
    trigger.assert_any_await("commodity-id", "XAUUSD", "price", 2000.0, market="commodity")
    stock, commodity = session.execute.await_args_list[-2:]
    assert "s.fetched_at BETWEEN :quote_cutoff AND :now_utc" in str(stock.args[0])
    assert stock.args[1] == {
        "symbols": ["TSETEST"],
        "quote_cutoff": datetime(2026, 12, 6, 6, 15, tzinfo=UTC),
        "now_utc": datetime(2026, 12, 6, 6, 30, tzinfo=UTC),
    }
    sql = str(commodity.args[0].compile(compile_kwargs={"literal_binds": True}))
    assert f"time_unix BETWEEN {int(now.timestamp()) - 900} AND {int(now.timestamp())}" in sql


@pytest.mark.asyncio
async def test_same_name_quotes_are_evaluated_separately_and_never_used_for_unbound_alerts():
    now = datetime(2026, 12, 6, 10, 0, tzinfo=timezone(timedelta(hours=3.5)))
    session = MagicMock()
    alerts = MagicMock()
    alerts.scalars.return_value.all.return_value = [
        SimpleNamespace(symbol="TSETEST", market="stock", condition={"field": "price"}),
        SimpleNamespace(symbol="XAUUSD", market="commodity", condition={"field": "price"}),
    ]
    no_rows = MagicMock()
    no_rows.fetchall.return_value = []
    stock_rows = MagicMock()
    stock_rows.fetchall.return_value = [
        SimpleNamespace(symbol="TSETEST", instrument_id="equity-id", price_last=100, trade_volume=50),
        SimpleNamespace(symbol="TSETEST", instrument_id="second-equity", price_last=150, trade_volume=50),
        SimpleNamespace(symbol="TSETEST", instrument_id=None, price_last=999, trade_volume=50),
    ]
    commodity_rows = MagicMock()
    commodity_rows.fetchall.return_value = [
        SimpleNamespace(symbol="XAUUSD", instrument_id="commodity-id", price=2000),
        SimpleNamespace(symbol="XAUUSD", instrument_id="second-commodity", price=2050),
    ]
    session.execute = AsyncMock(side_effect=[alerts, no_rows, no_rows, no_rows, stock_rows, commodity_rows])
    session.commit = AsyncMock()
    factory = MagicMock()
    factory.return_value.__aenter__.return_value = session

    with patch("jobs.market_hours._now_tehran", return_value=now), \
         patch("jobs.market_hours.tehran_market_open_for_decision", return_value=True), \
         patch("brsapi.fund_nav_schedule.load_fund_nav_sessions", return_value={}), \
         patch("core.database.async_session_factory", factory), \
         patch("services.alert_service.AlertService.evaluate_and_trigger", new=AsyncMock(return_value=[])) as trigger:
        result = await EvaluateAlertsJob().execute(_ctx())

    assert result.success, result.error
    assert result.data["evaluated"] == 4
    trigger.assert_any_await("equity-id", "TSETEST", "price", 100.0, market="stock", allow_symbol_fallback=False)
    trigger.assert_any_await("commodity-id", "XAUUSD", "price", 2000.0, market="commodity", allow_symbol_fallback=False)
    trigger.assert_any_await("second-equity", "TSETEST", "price", 150.0, market="stock", allow_symbol_fallback=False)
    trigger.assert_any_await("second-commodity", "XAUUSD", "price", 2050.0, market="commodity", allow_symbol_fallback=False)
    assert trigger.await_count == 4
