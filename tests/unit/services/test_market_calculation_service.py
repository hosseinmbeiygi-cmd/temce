"""Service/schema integration tests using an in-memory repository fake.

No database, network or clock dependency is needed; the fake records the
arguments so the test can assert the service loads pre-range bars for correct
adjustment and still slices the response to the requested window.
"""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest
from pydantic import ValidationError

from schemas.api.market_calculations import MarketCalculationRequest
from services.market_calculations.service import MarketCalculationService


def _bars() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": pd.date_range("2024-01-01", periods=4, freq="D"),
            "open": [100.0, 100.0, 50.0, 50.0],
            "high": [101.0, 101.0, 51.0, 51.0],
            "low": [99.0, 99.0, 49.0, 49.0],
            "close": [100.0, 100.0, 50.0, 50.0],
            "volume": [1000.0, 1000.0, 1000.0, 1000.0],
            "value": [10_000_000_000.0] * 4,
            "trade_count": [100] * 4,
        }
    )


def _actions() -> pd.DataFrame:
    return pd.DataFrame(
        [{"ex_date": pd.Timestamp("2024-01-03"), "action_type": "capital_increase", "ratio": 1.0, "dps": 0.0}]
    )


def _real_legal() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": pd.date_range("2024-01-01", periods=4, freq="D"),
            "real_buy_count": [10.0] * 4,
            "real_sell_count": [10.0] * 4,
            "legal_buy_count": [2.0] * 4,
            "legal_sell_count": [2.0] * 4,
            "real_buy_volume": [5000.0] * 4,
            "real_sell_volume": [2000.0] * 4,
            "legal_buy_volume": [3000.0] * 4,
            "legal_sell_volume": [3000.0] * 4,
            "real_buy_value": [5_000_000_000.0] * 4,
            "real_sell_value": [1_000_000_000.0] * 4,
            "legal_buy_value": [3_000_000_000.0] * 4,
            "legal_sell_value": [3_000_000_000.0] * 4,
        }
    )


class FakeRepository:
    def __init__(self, bars: pd.DataFrame, actions: pd.DataFrame, real_legal: pd.DataFrame) -> None:
        self.bars = bars
        self.actions = actions
        self.real_legal = real_legal
        self.calls: list[tuple[str, object, object]] = []

    async def load_bars(
        self, symbol: str, start_date: date | None = None, end_date: date | None = None
    ) -> pd.DataFrame:
        self.calls.append(("load_bars", start_date, end_date))
        return self.bars

    async def load_corporate_actions(self, symbol: str, *, as_of: date) -> pd.DataFrame:
        self.calls.append(("load_corporate_actions", as_of, None))
        return self.actions

    async def load_real_legal(
        self, symbol: str, start_date: date | None = None, end_date: date | None = None
    ) -> pd.DataFrame:
        self.calls.append(("load_real_legal", start_date, end_date))
        return self.real_legal


async def test_calculate_slices_after_adjustment_and_is_json_safe() -> None:
    repository = FakeRepository(_bars(), _actions(), _real_legal())
    service = MarketCalculationService(repository)
    request = MarketCalculationRequest(
        symbol="TEST",
        start_date=date(2024, 1, 2),
        end_date=date(2024, 1, 4),
        include_indicators=True,
    )
    response = await service.calculate(request)

    assert [bar.trade_date for bar in response.bars] == [date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4)]
    # The pre-range bar on Jan 1 supplied the reference price, so Jan 2 is adjusted by 0.5.
    assert response.bars[0].price_factor == pytest.approx(0.5)
    assert response.bars[0].close_adj == pytest.approx(50.0)
    assert response.bars[1].price_factor == pytest.approx(1.0)
    assert response.bars[1].close_adj == pytest.approx(50.0)
    assert len(response.corporate_actions) == 1
    assert response.corporate_actions[0].action_type == "capital_increase"
    assert len(response.indicators) == 3
    assert response.indicators[0].real_buy_per_capita_rial == pytest.approx(500_000_000.0)
    assert response.metadata["bar_count"] == 3
    assert response.metadata["adjusted_bar_count"] == 4

    serialized = response.model_dump_json()
    assert "NaN" not in serialized
    assert "null" in serialized

    assert ("load_bars", None, date(2024, 1, 4)) in repository.calls
    assert ("load_corporate_actions", date(2024, 1, 4), None) in repository.calls


async def test_action_after_last_observed_bar_is_not_applied() -> None:
    actions = pd.DataFrame(
        [{"ex_date": pd.Timestamp("2024-01-05"), "action_type": "capital_increase", "ratio": 1.0, "dps": 0.0}]
    )
    repository = FakeRepository(_bars(), actions, _real_legal())
    response = await MarketCalculationService(repository).calculate(
        MarketCalculationRequest(symbol="TEST", end_date=date(2024, 1, 10))
    )

    assert all(bar.price_factor == pytest.approx(1.0) for bar in response.bars)
    assert response.end_date == date(2024, 1, 10)
    # The decision date cannot exceed the last observed bar (Jan 4).
    assert ("load_corporate_actions", date(2024, 1, 4), None) in repository.calls
    assert "NaN" not in response.model_dump_json()


async def test_calculate_without_real_legal_warns_and_keeps_nulls() -> None:
    repository = FakeRepository(_bars(), _actions(), pd.DataFrame())
    service = MarketCalculationService(repository)
    response = await service.calculate(
        MarketCalculationRequest(symbol="TEST", start_date=date(2024, 1, 2), end_date=date(2024, 1, 4))
    )

    assert any("real/legal" in warning for warning in response.warnings)
    assert response.indicators
    assert all(row.real_buy_share is None for row in response.indicators)
    assert all(row.smart_money_signal == "insufficient_data" for row in response.indicators)
    assert "NaN" not in response.model_dump_json()


async def test_calculate_without_indicators_skips_real_legal_query() -> None:
    repository = FakeRepository(_bars(), _actions(), _real_legal())
    service = MarketCalculationService(repository)
    response = await service.calculate(
        MarketCalculationRequest(symbol="TEST", include_indicators=False, end_date=date(2024, 1, 4))
    )

    assert response.indicators == []
    assert all(call[0] != "load_real_legal" for call in repository.calls)
    assert len(response.bars) == 4


async def test_calculate_empty_bars_returns_warning_without_action_query() -> None:
    empty = pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume"])
    repository = FakeRepository(empty, _actions(), _real_legal())
    response = await MarketCalculationService(repository).calculate(MarketCalculationRequest(symbol="EMPTY"))

    assert response.bars == []
    assert response.corporate_actions == []
    assert any("no OHLCV bars" in warning for warning in response.warnings)
    assert all(call[0] != "load_corporate_actions" for call in repository.calls)


async def test_calculate_requires_repository() -> None:
    with pytest.raises(RuntimeError, match="requires a repository"):
        await MarketCalculationService().calculate(MarketCalculationRequest(symbol="TEST"))


def test_request_rejects_reversed_range() -> None:
    with pytest.raises(ValidationError):
        MarketCalculationRequest(symbol="TEST", start_date=date(2024, 2, 1), end_date=date(2024, 1, 1))


def test_calculate_frames_supports_backtest_callers_without_repository() -> None:
    service = MarketCalculationService()
    response = service.calculate_frames(
        "TEST",
        _bars(),
        actions=_actions(),
        real_legal=_real_legal(),
        start_date=date(2024, 1, 2),
        end_date=date(2024, 1, 4),
        data_source="backtest",
    )

    assert response.metadata["data_source"] == "backtest"
    assert len(response.bars) == 3
    assert response.bars[0].close_adj == pytest.approx(50.0)
