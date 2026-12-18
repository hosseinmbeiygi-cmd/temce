"""The BRSAPI fetch day must not be used as the stock trade day."""

from datetime import date

import pytest

from services.risk_metrics import PortfolioRiskService
from services.signal_backtest_engine import SignalBacktestEngine


class RecordingSession:
    def __init__(self, rows):
        self.rows = rows
        self.sql = ""
        self.params = {}

    async def execute(self, query, params):
        self.sql = str(query)
        self.params = params
        return self

    def fetchall(self):
        return self.rows


async def test_portfolio_uses_stock_trade_date_for_series():
    day = date(2026, 12, 2)
    session = RecordingSession([("TEST", day, 6120)])
    result = await PortfolioRiskService(session).price_series(["TEST"])
    assert result == {"TEST": [(day, 6120.0)]}
    assert "jalali_to_gregorian(date) AS trade_day" in session.sql
    assert "ORDER BY symbol, trade_day" in session.sql
    assert "gregorian_date" not in session.sql


@pytest.mark.parametrize(
    ("market", "column"),
    [("stock", "jalali_to_gregorian(date)"), ("gold", "gregorian_date")],
)
async def test_signal_backtest_filters_and_sorts_by_market_trade_day(market, column):
    anchor = date(2026, 12, 1)
    day = date(2026, 12, 2)
    session = RecordingSession([(day, 5940, 6140, 5890, 6120)])
    bars = await SignalBacktestEngine()._fetch_future_prices(
        session, "TEST", market, 6000, 5, from_date=anchor
    )
    assert bars[0]["date"] == day.isoformat()
    assert f"{column} > :from_date" in session.sql
    assert f"ORDER BY {column} ASC" in session.sql
    assert session.params["from_date"] == anchor
