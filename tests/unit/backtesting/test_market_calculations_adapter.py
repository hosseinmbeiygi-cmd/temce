"""Backtest adapter tests: date-indexed output, slicing and no look-ahead."""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from backtesting.data.market_calculations import prepare_backtest_data


def _bars() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": pd.date_range("2024-01-01", periods=4, freq="D"),
            "open": [100.0, 100.0, 50.0, 50.0],
            "high": [101.0, 101.0, 51.0, 51.0],
            "low": [99.0, 99.0, 49.0, 49.0],
            "close": [100.0, 100.0, 50.0, 50.0],
            "volume": [1000.0, 1000.0, 1000.0, 1000.0],
        }
    )


def _actions() -> pd.DataFrame:
    return pd.DataFrame(
        [{"ex_date": pd.Timestamp("2024-01-03"), "action_type": "capital_increase", "ratio": 1.0, "dps": 0.0}]
    )


def test_prepare_backtest_data_is_date_indexed_and_sliced_after_adjustment() -> None:
    data = prepare_backtest_data(
        _bars(),
        _actions(),
        start_date=date(2024, 1, 2),
        end_date=date(2024, 1, 4),
    )

    assert list(data.bars.index) == [pd.Timestamp("2024-01-02"), pd.Timestamp("2024-01-03"), pd.Timestamp("2024-01-04")]
    assert data.bars["close_adj"].tolist() == pytest.approx([50.0, 50.0, 50.0])
    assert list(data.adjusted_prices().columns) == ["open_adj", "high_adj", "low_adj", "close_adj", "volume_adj"]
    assert "mfi_14" in data.feature_frame().columns
    assert data.returns().index.equals(data.bars.index)


def test_prepare_backtest_data_respects_decision_date() -> None:
    data = prepare_backtest_data(_bars(), _actions(), as_of=date(2024, 1, 2))
    assert data.bars["price_factor"].tolist() == pytest.approx([1.0, 1.0, 1.0, 1.0])


def test_prepare_backtest_data_ignores_actions_after_last_observed_bar() -> None:
    actions = pd.DataFrame(
        [{"ex_date": pd.Timestamp("2024-01-05"), "action_type": "capital_increase", "ratio": 1.0, "dps": 0.0}]
    )
    data = prepare_backtest_data(_bars(), actions, end_date=date(2024, 1, 10))
    assert data.bars["price_factor"].tolist() == pytest.approx([1.0, 1.0, 1.0, 1.0])


def test_prepare_backtest_data_without_indicators_and_empty_input() -> None:
    data = prepare_backtest_data(_bars(), _actions(), include_indicators=False)
    assert data.indicators.empty
    assert data.feature_frame().equals(data.bars)

    empty = pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume"])
    empty_data = prepare_backtest_data(empty)
    assert empty_data.bars.empty
    assert empty_data.indicators.empty
    assert empty_data.actions.empty
    assert empty_data.adjusted_prices().empty
    assert empty_data.returns().empty
