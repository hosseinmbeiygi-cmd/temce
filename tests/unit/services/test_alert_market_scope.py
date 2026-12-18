"""Regression coverage for market-specific alert evaluation."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from services.alert_service import AlertService


@pytest.mark.asyncio
async def test_resolved_instrument_only_uses_ticker_fallback_for_unresolved_alerts():
    session = MagicMock()
    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=result)

    await AlertService(session).evaluate_and_trigger("instrument-1", "REUSED", "price", 100.0)
    statement = session.execute.call_args.args[0]
    sql = str(statement.compile(compile_kwargs={"literal_binds": True}))
    assert "alerts.instrument_id = 'instrument-1'" in sql
    assert "alerts.symbol = 'REUSED' AND (alerts.instrument_id IS NULL OR alerts.instrument_id = '')" in sql


@pytest.mark.asyncio
async def test_name_only_quote_cannot_trigger_id_bound_alerts():
    session = MagicMock()
    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=result)

    await AlertService(session).evaluate_and_trigger("", "REUSED", "price", 100.0)
    statement = session.execute.call_args.args[0]
    sql = str(statement.compile(compile_kwargs={"literal_binds": True}))
    assert "alerts.symbol = 'REUSED' AND (alerts.instrument_id IS NULL OR alerts.instrument_id = '')" in sql


@pytest.mark.asyncio
async def test_commodity_evaluation_query_is_market_scoped():
    session = MagicMock()
    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=result)

    await AlertService(session).evaluate_and_trigger("", "XAUUSD", "price", 2_000.0, market="commodity")

    statement = session.execute.call_args.args[0]
    sql = str(statement.compile(compile_kwargs={"literal_binds": True}))
    assert "alerts.market = 'commodity'" in sql


@pytest.mark.asyncio
async def test_legacy_stock_evaluation_accepts_empty_market_rows():
    session = MagicMock()
    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=result)

    await AlertService(session).evaluate_and_trigger("", "فولاد", "price", 50_000.0, market="stock")

    statement = session.execute.call_args.args[0]
    sql = str(statement.compile(compile_kwargs={"literal_binds": True}))
    assert "alerts.market IS NULL" in sql
    assert "alerts.market IN ('', 'stock', 'fund', 'gold', 'option', 'ime', 'equity', 'etf')" in sql

