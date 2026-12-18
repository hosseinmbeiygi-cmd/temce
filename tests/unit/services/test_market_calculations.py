"""Benchmark tests for the pure market-calculation core.

Every expected number below is derived by hand (or from the documented TSE
formula) and written as a literal so a regression cannot silently change the
result.
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest

from services.market_calculations.adjustment import (
    InvalidCorporateActionError,
    InvalidOHLCVError,
    compute_adjusted_ohlcv,
    cumulative_price_factors,
)
from services.market_calculations.indicators import IndicatorConfig, compute_market_indicators


def _bars(closes: list[float], *, volumes: list[float] | None = None, start: str = "2024-01-01") -> pd.DataFrame:
    close = np.asarray(closes, dtype=float)
    volume = np.asarray(volumes if volumes is not None else [1000.0] * len(closes), dtype=float)
    return pd.DataFrame(
        {
            "date": pd.date_range(start, periods=len(closes), freq="D"),
            "open": close,
            "high": close + 1.0,
            "low": close - 1.0,
            "close": close,
            "volume": volume,
        }
    )


def _action(ex_date: str, action_type: str = "capital_increase", ratio: float = 1.0, dps: float = 0.0) -> pd.DataFrame:
    return pd.DataFrame([{"ex_date": pd.Timestamp(ex_date), "action_type": action_type, "ratio": ratio, "dps": dps}])


def test_capital_increase_adjusts_prices_and_volume() -> None:
    frame = _bars([100.0, 100.0, 50.0, 50.0])
    result = compute_adjusted_ohlcv(frame, _action("2024-01-03"))

    assert result.frame["price_factor"].tolist() == [0.5, 0.5, 1.0, 1.0]
    assert result.frame["volume_factor"].tolist() == [2.0, 2.0, 1.0, 1.0]
    assert result.frame["close_adj"].tolist() == [50.0, 50.0, 50.0, 50.0]
    assert result.frame["volume_adj"].tolist() == [2000.0, 2000.0, 1000.0, 1000.0]
    assert result.actions.iloc[0]["price_factor"] == pytest.approx(0.5)
    assert result.actions.iloc[0]["volume_factor"] == pytest.approx(2.0)


def test_dividend_uses_prior_close_not_ex_date_close() -> None:
    # Cum close 100, DPS 10, ex-date close 90.  The defensible factor is
    # (100 - 10) / 100 = 0.90, which makes the adjusted series continuous.
    frame = _bars([100.0, 100.0, 90.0, 90.0])
    result = compute_adjusted_ohlcv(frame, _action("2024-01-03", "dividend", ratio=0.0, dps=10.0))

    assert result.frame["price_factor"].tolist() == pytest.approx([0.9, 0.9, 1.0, 1.0])
    assert result.frame["close_adj"].tolist() == pytest.approx([90.0, 90.0, 90.0, 90.0])
    # The ex-date close is NOT used: that would produce 88.888... and a fake +1.25% jump.
    assert result.frame["close_adj"].iloc[0] != pytest.approx(88.888888, abs=1e-4)


def test_capital_increase_and_dividend_multiply() -> None:
    frame = _bars([100.0, 100.0, 45.0, 45.0])
    actions = pd.DataFrame(
        [
            {"ex_date": "2024-01-03", "action_type": "capital_increase", "ratio": 1.0, "dps": 0.0},
            {"ex_date": "2024-01-03", "action_type": "dividend", "ratio": 0.0, "dps": 10.0},
        ]
    )
    result = compute_adjusted_ohlcv(frame, actions)

    assert result.frame["price_factor"].tolist() == pytest.approx([0.45, 0.45, 1.0, 1.0])
    assert result.frame["close_adj"].tolist() == pytest.approx([45.0, 45.0, 45.0, 45.0])


def test_split_and_reverse_split() -> None:
    split = compute_adjusted_ohlcv(_bars([100.0, 100.0, 50.0, 50.0]), _action("2024-01-03", "stock_split", ratio=2.0))
    assert split.frame["price_factor"].tolist() == pytest.approx([0.5, 0.5, 1.0, 1.0])
    assert split.frame["close_adj"].tolist() == pytest.approx([50.0, 50.0, 50.0, 50.0])

    reverse = compute_adjusted_ohlcv(
        _bars([50.0, 50.0, 100.0, 100.0]),
        _action("2024-01-03", "reverse_split", ratio=0.5),
    )
    assert reverse.frame["price_factor"].tolist() == pytest.approx([2.0, 2.0, 1.0, 1.0])
    assert reverse.frame["close_adj"].tolist() == pytest.approx([100.0, 100.0, 100.0, 100.0])


def test_timezone_aware_dates_preserve_local_calendar_day() -> None:
    frame = _bars([100.0, 100.0, 50.0, 50.0])
    actions = pd.DataFrame(
        [
            {
                "ex_date": pd.Timestamp("2024-01-03 00:00:00+03:30"),
                "action_type": "capital_increase",
                "ratio": 1.0,
                "dps": 0.0,
            }
        ]
    )
    result = compute_adjusted_ohlcv(frame, actions, as_of=pd.Timestamp("2024-01-03 09:00:00+03:30"))
    assert result.frame["price_factor"].tolist() == pytest.approx([0.5, 0.5, 1.0, 1.0])


def test_ex_date_on_non_trading_day_uses_previous_bar() -> None:
    frame = _bars([100.0, 100.0, 90.0, 90.0])
    frame["date"] = pd.to_datetime(["2024-01-01", "2024-01-02", "2024-01-04", "2024-01-05"])
    result = compute_adjusted_ohlcv(frame, _action("2024-01-03", "dividend", ratio=0.0, dps=10.0))

    assert result.frame["price_factor"].tolist() == pytest.approx([0.9, 0.9, 1.0, 1.0])
    assert result.frame["close_adj"].tolist() == pytest.approx([90.0, 90.0, 90.0, 90.0])


def test_event_before_first_bar_is_already_embedded_in_quotes() -> None:
    # Backward adjustment only rewrites bars strictly before an ex-date.  A
    # series that starts after the event is already on the post-event basis.
    frame = _bars([100.0, 100.0])
    result = compute_adjusted_ohlcv(frame, _action("2023-12-31", ratio=1.0))
    assert result.frame["price_factor"].tolist() == pytest.approx([1.0, 1.0])
    assert result.frame["close_adj"].tolist() == pytest.approx([100.0, 100.0])


def test_as_of_prevents_future_event_lookahead() -> None:
    frame = _bars([100.0, 100.0, 50.0, 50.0])
    actions = _action("2024-01-03")

    before = compute_adjusted_ohlcv(frame, actions, as_of=date(2024, 1, 2))
    assert before.frame["price_factor"].tolist() == [1.0, 1.0, 1.0, 1.0]

    on_ex_date = compute_adjusted_ohlcv(frame, actions, as_of=date(2024, 1, 3))
    assert on_ex_date.frame["price_factor"].tolist() == [0.5, 0.5, 1.0, 1.0]


def test_cumulative_price_factors_convenience() -> None:
    # Only Jan 1 is strictly before the Jan 2 ex-date.
    factors = cumulative_price_factors(_bars([100.0, 100.0, 50.0]), _action("2024-01-02"))
    assert factors.tolist() == pytest.approx([0.5, 1.0, 1.0])
    assert isinstance(factors.index, pd.DatetimeIndex)


def test_dividend_without_reference_close_is_explicit() -> None:
    frame = _bars([100.0, 90.0])
    actions = _action("2024-01-01", "dividend", ratio=0.0, dps=10.0)

    with pytest.raises(InvalidCorporateActionError):
        compute_adjusted_ohlcv(frame, actions)

    lenient = compute_adjusted_ohlcv(frame, actions, strict=False)
    assert lenient.frame["price_factor"].tolist() == [1.0, 1.0]
    assert lenient.warnings


def test_dividend_larger_than_prior_close_is_rejected_in_strict_mode() -> None:
    frame = _bars([100.0, 100.0, 10.0])
    actions = _action("2024-01-03", "dividend", ratio=0.0, dps=150.0)
    with pytest.raises(InvalidCorporateActionError):
        compute_adjusted_ohlcv(frame, actions)

    lenient = compute_adjusted_ohlcv(frame, actions, strict=False)
    assert lenient.frame["price_factor"].tolist() == [1.0, 1.0, 1.0]
    assert lenient.warnings


def test_invalid_corporate_actions_raise() -> None:
    frame = _bars([100.0, 100.0])
    with pytest.raises(InvalidCorporateActionError):
        compute_adjusted_ohlcv(frame, _action("2024-01-02", ratio=-1.0))
    with pytest.raises(InvalidCorporateActionError):
        compute_adjusted_ohlcv(frame, _action("2024-01-02", "stock_split", ratio=0.0))
    with pytest.raises(InvalidCorporateActionError):
        compute_adjusted_ohlcv(frame, _action("2024-01-02", "dividend", ratio=0.0, dps=-1.0))
    with pytest.raises(InvalidCorporateActionError):
        compute_adjusted_ohlcv(frame, _action("2024-01-02", "mystery_action"))


def test_nullable_action_numbers_raise_domain_error() -> None:
    actions = pd.DataFrame(
        {
            "ex_date": [pd.Timestamp("2024-01-02")],
            "action_type": ["capital_increase"],
            "ratio": pd.array([1.0], dtype="Float64"),
            "dps": pd.array([pd.NA], dtype="Float64"),
        }
    )
    with pytest.raises(InvalidCorporateActionError, match="dps"):
        compute_adjusted_ohlcv(_bars([100.0, 100.0]), actions)


def test_duplicate_or_negative_bars_raise() -> None:
    duplicate = _bars([100.0, 100.0])
    duplicate.loc[1, "date"] = duplicate.loc[0, "date"]
    with pytest.raises(InvalidOHLCVError):
        compute_adjusted_ohlcv(duplicate)

    negative = _bars([100.0, 100.0])
    negative.loc[0, "volume"] = -1.0
    with pytest.raises(InvalidOHLCVError):
        compute_adjusted_ohlcv(negative)


def test_input_frames_are_not_mutated_and_datetime_index_is_accepted() -> None:
    frame = _bars([100.0, 100.0, 50.0, 50.0])
    actions = _action("2024-01-03")
    frame_before = frame.copy(deep=True)
    actions_before = actions.copy(deep=True)

    compute_adjusted_ohlcv(frame, actions)
    pd.testing.assert_frame_equal(frame, frame_before)
    pd.testing.assert_frame_equal(actions, actions_before)

    indexed = frame.set_index("date")
    result = compute_adjusted_ohlcv(indexed, actions)
    assert "date" in result.frame.columns
    assert result.frame["price_factor"].tolist() == [0.5, 0.5, 1.0, 1.0]


def test_indicator_real_legal_and_smart_money_benchmarks() -> None:
    frame = pd.DataFrame(
        [
            {
                "date": pd.Timestamp("2024-01-01"),
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.0,
                "volume": 800.0,
                "value": 10_000_000_000.0,
                "base_volume": 1000.0,
                "real_buy_count": 10.0,
                "real_sell_count": 10.0,
                "legal_buy_count": 4.0,
                "legal_sell_count": 4.0,
                "real_buy_volume": 5000.0,
                "real_sell_volume": 2000.0,
                "legal_buy_volume": 3000.0,
                "legal_sell_volume": 3000.0,
                "real_buy_value": 5_000_000_000.0,
                "real_sell_value": 1_000_000_000.0,
                "legal_buy_value": 3_000_000_000.0,
                "legal_sell_value": 3_000_000_000.0,
            }
        ]
    )
    out = compute_market_indicators(frame).iloc[0]

    assert out["real_buy_share"] == pytest.approx(0.625)
    assert out["real_sell_share"] == pytest.approx(0.4)
    assert out["real_buy_sell_volume_ratio"] == pytest.approx(2.5)
    assert out["real_buy_sell_value_ratio"] == pytest.approx(5.0)
    assert out["real_buy_per_capita_rial"] == pytest.approx(500_000_000.0)
    assert out["real_sell_per_capita_rial"] == pytest.approx(100_000_000.0)
    assert out["real_per_capita_ratio"] == pytest.approx(5.0)
    assert out["volume_base_factor"] == pytest.approx(0.8)
    assert out["buyer_power_ratio"] == pytest.approx(2.0)
    assert out["real_net_flow_volume"] == pytest.approx(3000.0)
    assert out["real_net_flow_value"] == pytest.approx(4_000_000_000.0)
    assert out["real_net_flow_ratio"] == pytest.approx(0.4)
    assert out["smart_money_pressure"] == pytest.approx(2.0 / 3.0)
    assert out["smart_money_signal"] == "inflow"


def test_smart_money_signal_outflow_neutral_and_insufficient() -> None:
    def row(*, buy_value: float, buy_count: float, sell_value: float, sell_count: float) -> pd.DataFrame:
        return pd.DataFrame(
            [
                {
                    "date": pd.Timestamp("2024-01-01"),
                    "open": 10.0,
                    "high": 10.0,
                    "low": 10.0,
                    "close": 10.0,
                    "volume": 100.0,
                    "real_buy_count": buy_count,
                    "real_sell_count": sell_count,
                    "real_buy_value": buy_value,
                    "real_sell_value": sell_value,
                }
            ]
        )

    outflow = compute_market_indicators(
        row(buy_value=1_000_000_000, buy_count=100, sell_value=1_000_000_000, sell_count=10)
    )
    assert outflow.iloc[0]["smart_money_signal"] == "outflow"

    neutral = compute_market_indicators(
        row(buy_value=2_000_000_000, buy_count=100, sell_value=1_500_000_000, sell_count=100)
    )
    assert neutral.iloc[0]["smart_money_signal"] == "neutral"

    # 50x per-capita but buy value below the 1bn Rial floor -> neutral, not inflow.
    below_floor = compute_market_indicators(
        row(buy_value=500_000_000, buy_count=10, sell_value=100_000_000, sell_count=100)
    )
    assert below_floor.iloc[0]["smart_money_signal"] == "neutral"

    insufficient = compute_market_indicators(
        row(buy_value=5_000_000_000, buy_count=0, sell_value=1_000_000_000, sell_count=0)
    )
    assert insufficient.iloc[0]["smart_money_signal"] == "insufficient_data"


def test_money_flow_index_known_values() -> None:
    mixed = pd.DataFrame(
        {
            "date": pd.date_range("2024-01-01", periods=4, freq="D"),
            "open": [10.0, 11.0, 10.5, 11.5],
            "high": [10.0, 11.0, 10.5, 11.5],
            "low": [10.0, 11.0, 10.5, 11.5],
            "close": [10.0, 11.0, 10.5, 11.5],
            "volume": [100.0, 100.0, 100.0, 100.0],
        }
    )
    mixed_out = compute_market_indicators(mixed, config=IndicatorConfig(mfi_window=2))
    assert mixed_out["mfi_2"].iloc[-1] == pytest.approx(52.2727272727)
    assert mixed_out["mfi_2"].iloc[2] == pytest.approx(51.1627906977)

    up = pd.DataFrame(
        {
            "date": pd.date_range("2024-01-01", periods=15, freq="D"),
            "open": [float(i) for i in range(10, 25)],
            "high": [float(i) for i in range(10, 25)],
            "low": [float(i) for i in range(10, 25)],
            "close": [float(i) for i in range(10, 25)],
            "volume": [100.0] * 15,
        }
    )
    assert compute_market_indicators(up, config=IndicatorConfig(mfi_window=14))["mfi_14"].iloc[-1] == pytest.approx(
        100.0
    )

    down = up.copy()
    down[["open", "high", "low", "close"]] = down[["open", "high", "low", "close"]].iloc[::-1].to_numpy()
    assert compute_market_indicators(down, config=IndicatorConfig(mfi_window=14))["mfi_14"].iloc[-1] == pytest.approx(
        0.0
    )

    flat = up.copy()
    flat[["open", "high", "low", "close"]] = 10.0
    assert compute_market_indicators(flat, config=IndicatorConfig(mfi_window=14))["mfi_14"].iloc[-1] == pytest.approx(
        50.0
    )


def test_chaikin_money_flow_known_value() -> None:
    frame = pd.DataFrame(
        {
            "date": pd.date_range("2024-01-01", periods=3, freq="D"),
            "open": [10.0, 11.5, 9.5],
            "high": [11.0, 12.0, 11.0],
            "low": [9.0, 10.0, 9.0],
            "close": [10.0, 11.5, 9.5],
            "volume": [100.0, 200.0, 100.0],
        }
    )
    out = compute_market_indicators(frame, config=IndicatorConfig(cmf_window=2))
    assert out["cmf_2"].iloc[1] == pytest.approx(1.0 / 3.0)
    assert out["cmf_2"].iloc[2] == pytest.approx(1.0 / 6.0)


def test_relative_volume_and_missing_breakdown() -> None:
    frame = pd.DataFrame(
        {
            "date": pd.date_range("2024-01-01", periods=3, freq="D"),
            "open": [10.0, 10.0, 10.0],
            "high": [10.0, 10.0, 10.0],
            "low": [10.0, 10.0, 10.0],
            "close": [10.0, 10.0, 10.0],
            "volume": [100.0, 100.0, 300.0],
        }
    )
    out = compute_market_indicators(frame, config=IndicatorConfig(relative_volume_window=2))
    assert out["relative_volume_2"].iloc[2] == pytest.approx(1.5)
    assert out["buyer_power_ratio"].isna().all()
    assert (out["smart_money_signal"] == "insufficient_data").all()


def test_relational_merge_and_no_mutation() -> None:
    bars = _bars([100.0, 100.0])
    breakdown = pd.DataFrame(
        {
            "date": bars["date"],
            "real_buy_count": [10.0, 10.0],
            "real_sell_count": [10.0, 10.0],
            "real_buy_volume": [5000.0, 5000.0],
            "real_sell_volume": [2000.0, 2000.0],
            "real_buy_value": [5_000_000_000.0, 5_000_000_000.0],
            "real_sell_value": [1_000_000_000.0, 1_000_000_000.0],
        }
    )
    bars_before = bars.copy(deep=True)
    breakdown_before = breakdown.copy(deep=True)
    out = compute_market_indicators(bars, breakdown)
    assert out["real_buy_sell_volume_ratio"].tolist() == pytest.approx([2.5, 2.5])
    pd.testing.assert_frame_equal(bars, bars_before)
    pd.testing.assert_frame_equal(breakdown, breakdown_before)

    duplicate = pd.concat([breakdown, breakdown.iloc[[0]]], ignore_index=True)
    with pytest.raises(Exception, match="duplicate trade dates"):
        compute_market_indicators(bars, duplicate)


def test_invalid_indicator_config() -> None:
    with pytest.raises(ValueError):
        IndicatorConfig(mfi_window=0)
    with pytest.raises(ValueError):
        IndicatorConfig(smart_money_per_capita_ratio=1.0)
