"""Vectorised liquidity, real/legal and smart-money indicators.

The functions in this module operate on a clean daily OHLCV frame plus an
optional real/legal breakdown. They never read a database and never mutate the
caller's frames. Every rolling window is trailing (no future bars), so the
output can be joined to the close of the same day in a backtest without
look-ahead.

Canonical real/legal columns:
    real_buy_count, real_sell_count, legal_buy_count, legal_sell_count,
    real_buy_volume, real_sell_volume, legal_buy_volume, legal_sell_volume,
    real_buy_value, real_sell_value, legal_buy_value, legal_sell_value.

Values are Rial. Counts are natural-person/legal-entity trade counts. The
``*_per_capita_rial`` outputs therefore stay in Rial; callers that want million
Toman can divide by 10**7.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from services.market_calculations.adjustment import InvalidOHLCVError, MarketCalculationError

_REAL_COLUMNS = (
    "real_buy_count",
    "real_sell_count",
    "legal_buy_count",
    "legal_sell_count",
    "real_buy_volume",
    "real_sell_volume",
    "legal_buy_volume",
    "legal_sell_volume",
    "real_buy_value",
    "real_sell_value",
    "legal_buy_value",
    "legal_sell_value",
)


@dataclass(frozen=True)
class IndicatorConfig:
    """Window/threshold settings for :func:`compute_market_indicators`."""

    mfi_window: int = 14
    cmf_window: int = 20
    relative_volume_window: int = 20
    smart_money_per_capita_ratio: float = 5.0
    smart_money_min_value_rial: float = 1_000_000_000.0

    def __post_init__(self) -> None:
        for name in ("mfi_window", "cmf_window", "relative_volume_window"):
            value = getattr(self, name)
            if not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if self.smart_money_per_capita_ratio <= 1.0:
            raise ValueError("smart_money_per_capita_ratio must be greater than 1")
        if self.smart_money_min_value_rial <= 0.0:
            raise ValueError("smart_money_min_value_rial must be positive")


def _series(frame: pd.DataFrame, column: str, *, required: bool = False) -> pd.Series:
    if column not in frame.columns:
        if required:
            raise InvalidOHLCVError(f"OHLCV frame missing column: {column!r}")
        return pd.Series(np.nan, index=frame.index, dtype=float)
    values = pd.to_numeric(frame[column], errors="coerce").astype(float)
    return values


def _safe_divide(numerator: pd.Series, denominator: pd.Series) -> pd.Series:
    """Element-wise division where a zero denominator yields NaN, not inf."""
    denominator = denominator.astype(float).replace(0.0, np.nan)
    result = numerator.astype(float) / denominator
    return result.replace([np.inf, -np.inf], np.nan)


def _prepare_bars(bars: pd.DataFrame) -> pd.DataFrame:
    if not isinstance(bars, pd.DataFrame):
        raise InvalidOHLCVError("bars must be a pandas DataFrame")
    frame = bars.copy()
    if "date" not in frame.columns:
        if isinstance(frame.index, pd.DatetimeIndex):
            frame = frame.reset_index(names="date")
        else:
            raise InvalidOHLCVError("bars must have a 'date' column or a DatetimeIndex")
    for column in ("open", "high", "low", "close", "volume"):
        if column not in frame.columns:
            raise InvalidOHLCVError(f"OHLCV frame missing column: {column!r}")

    dates = pd.to_datetime(frame["date"], errors="coerce")
    if dates.isna().any():
        raise InvalidOHLCVError("OHLCV date column contains invalid timestamps")
    if getattr(dates.dt, "tz", None) is not None:
        dates = dates.dt.tz_localize(None)
    frame["date"] = dates.dt.normalize()
    if frame["date"].duplicated().any():
        raise InvalidOHLCVError("OHLCV frame has duplicate trade dates")
    for column in ("open", "high", "low", "close", "volume"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
        if frame[column].isna().any():
            raise InvalidOHLCVError(f"OHLCV column {column!r} contains non-numeric/NaN values")
        if (frame[column] < 0).any():
            raise InvalidOHLCVError(f"OHLCV column {column!r} contains negative values")
    if (frame["high"] < frame["low"]).any():
        raise InvalidOHLCVError("OHLCV high is below low on at least one bar")
    return frame.sort_values("date", kind="stable").reset_index(drop=True)


def _merge_real_legal(frame: pd.DataFrame, real_legal: pd.DataFrame | None) -> pd.DataFrame:
    if real_legal is None:
        merged = frame
    else:
        if not isinstance(real_legal, pd.DataFrame):
            real_legal = pd.DataFrame(real_legal)
        breakdown = real_legal.copy()
        date_column = "date" if "date" in breakdown.columns else "trade_date"
        if date_column not in breakdown.columns:
            raise MarketCalculationError("real/legal frame needs a 'date' or 'trade_date' column")
        dates = pd.to_datetime(breakdown[date_column], errors="coerce")
        if dates.isna().any():
            raise MarketCalculationError("real/legal date column contains invalid timestamps")
        if getattr(dates.dt, "tz", None) is not None:
            dates = dates.dt.tz_localize(None)
        if date_column != "date":
            breakdown = breakdown.drop(columns=[date_column])
        breakdown["date"] = dates.dt.normalize()
        if breakdown["date"].duplicated().any():
            raise MarketCalculationError("real/legal frame has duplicate trade dates")
        overlap = [column for column in breakdown.columns if column != "date" and column in frame.columns]
        if overlap:
            raise MarketCalculationError(f"real/legal frame duplicates OHLCV columns: {overlap}")
        merged = frame.merge(breakdown, on="date", how="left", validate="one_to_one")

    for column in _REAL_COLUMNS:
        if column in merged.columns:
            merged[column] = pd.to_numeric(merged[column], errors="coerce").astype(float)
            if (merged[column].dropna() < 0).any():
                raise MarketCalculationError(f"real/legal column {column!r} contains negative values")
    return merged


def _money_flow_index(frame: pd.DataFrame, window: int) -> pd.Series:
    typical = (frame["high"] + frame["low"] + frame["close"]) / 3.0
    money_flow = typical * frame["volume"]
    delta = typical.diff()
    positive = money_flow.where(delta > 0, 0.0).mask(delta.isna())
    negative = money_flow.where(delta < 0, 0.0).mask(delta.isna())
    positive_sum = positive.rolling(window, min_periods=window).sum()
    negative_sum = negative.rolling(window, min_periods=window).sum()
    ratio = _safe_divide(positive_sum, negative_sum)
    mfi = 100.0 - (100.0 / (1.0 + ratio))
    mfi = mfi.mask((positive_sum == 0.0) & (negative_sum == 0.0), 50.0)
    mfi = mfi.mask((negative_sum == 0.0) & (positive_sum > 0.0), 100.0)
    mfi = mfi.mask((positive_sum == 0.0) & (negative_sum > 0.0), 0.0)
    return mfi


def _chaikin_money_flow(frame: pd.DataFrame, window: int) -> pd.Series:
    spread = frame["high"] - frame["low"]
    multiplier = _safe_divide((frame["close"] - frame["low"]) - (frame["high"] - frame["close"]), spread)
    multiplier = multiplier.where(spread > 0.0, 0.0).fillna(0.0)
    money_flow_volume = multiplier * frame["volume"]
    flow_sum = money_flow_volume.rolling(window, min_periods=window).sum()
    volume_sum = frame["volume"].rolling(window, min_periods=window).sum()
    return _safe_divide(flow_sum, volume_sum)


def compute_market_indicators(
    bars: pd.DataFrame,
    real_legal: pd.DataFrame | None = None,
    config: IndicatorConfig | None = None,
) -> pd.DataFrame:
    """Return a copy of *bars* enriched with liquidity/money-flow indicators.

    Added columns:

    * ``real_buy_share`` / ``real_sell_share`` — real buyers (sellers) as a
      share of the same side's total volume.
    * ``real_buy_sell_volume_ratio`` / ``real_buy_sell_value_ratio`` — raw
      real buy/sell pressure.
    * ``real_buy_per_capita_rial`` / ``real_sell_per_capita_rial`` and their
      ratio — TSE per-capita (average ticket) comparison.
    * ``volume_base_factor`` / ``buyer_power_ratio`` — the standard TSE buyer
      power formula, adjusted by ``min(1, volume / base_volume)``.
    * ``real_net_flow_volume`` / ``real_net_flow_value`` /
      ``real_net_flow_ratio`` — signed real-money flow.
    * ``smart_money_pressure`` in [-1, 1] and ``smart_money_signal`` in
      ``inflow | outflow | neutral | insufficient_data``.
    * ``mfi_<window>``, ``cmf_<window>``, ``relative_volume_<window>``.

    Missing real/legal columns produce NaN for the affected indicators instead
    of silently substituting zero.
    """
    settings = config or IndicatorConfig()
    frame = _merge_real_legal(_prepare_bars(bars), real_legal)

    real_buy_volume = _series(frame, "real_buy_volume")
    real_sell_volume = _series(frame, "real_sell_volume")
    legal_buy_volume = _series(frame, "legal_buy_volume")
    legal_sell_volume = _series(frame, "legal_sell_volume")
    real_buy_count = _series(frame, "real_buy_count")
    real_sell_count = _series(frame, "real_sell_count")
    real_buy_value = _series(frame, "real_buy_value")
    real_sell_value = _series(frame, "real_sell_value")
    legal_buy_value = _series(frame, "legal_buy_value")
    base_volume = _series(frame, "base_volume")
    trade_value = _series(frame, "value")

    total_volume = _series(frame, "total_volume")
    total_volume = total_volume.where(total_volume.notna(), frame["volume"])

    frame["real_buy_share"] = _safe_divide(real_buy_volume, real_buy_volume + legal_buy_volume)
    frame["real_sell_share"] = _safe_divide(real_sell_volume, real_sell_volume + legal_sell_volume)
    frame["real_buy_sell_volume_ratio"] = _safe_divide(real_buy_volume, real_sell_volume)
    frame["real_buy_sell_value_ratio"] = _safe_divide(real_buy_value, real_sell_value)

    buy_per_capita = _safe_divide(real_buy_value, real_buy_count)
    sell_per_capita = _safe_divide(real_sell_value, real_sell_count)
    frame["real_buy_per_capita_rial"] = buy_per_capita
    frame["real_sell_per_capita_rial"] = sell_per_capita
    frame["real_per_capita_ratio"] = _safe_divide(buy_per_capita, sell_per_capita)

    average_buy = _safe_divide(real_buy_volume, real_buy_count)
    average_sell = _safe_divide(real_sell_volume, real_sell_count)
    raw_buyer_power = _safe_divide(average_buy, average_sell)
    base_ratio = _safe_divide(total_volume, base_volume)
    base_factor = base_ratio.clip(upper=1.0).where(base_volume > 0.0, 1.0).fillna(1.0)
    frame["volume_base_factor"] = base_factor
    frame["buyer_power_ratio"] = raw_buyer_power * base_factor

    frame["real_net_flow_volume"] = real_buy_volume - real_sell_volume
    frame["real_net_flow_value"] = real_buy_value - real_sell_value
    buy_side_value = real_buy_value + legal_buy_value
    flow_denominator = trade_value.where(trade_value > 0.0, buy_side_value)
    frame["real_net_flow_ratio"] = _safe_divide(frame["real_net_flow_value"], flow_denominator)

    frame["smart_money_pressure"] = _safe_divide(buy_per_capita - sell_per_capita, buy_per_capita + sell_per_capita)
    insufficient = buy_per_capita.isna() | sell_per_capita.isna()
    inflow = (buy_per_capita >= settings.smart_money_per_capita_ratio * sell_per_capita) & (
        real_buy_value >= settings.smart_money_min_value_rial
    )
    outflow = (sell_per_capita >= settings.smart_money_per_capita_ratio * buy_per_capita) & (
        real_sell_value >= settings.smart_money_min_value_rial
    )
    frame["smart_money_signal"] = np.select(
        [insufficient.to_numpy(), inflow.fillna(False).to_numpy(), outflow.fillna(False).to_numpy()],
        ["insufficient_data", "inflow", "outflow"],
        default="neutral",
    )

    frame[f"mfi_{settings.mfi_window}"] = _money_flow_index(frame, settings.mfi_window)
    frame[f"cmf_{settings.cmf_window}"] = _chaikin_money_flow(frame, settings.cmf_window)
    volume_mean = (
        frame["volume"].rolling(settings.relative_volume_window, min_periods=settings.relative_volume_window).mean()
    )
    frame[f"relative_volume_{settings.relative_volume_window}"] = _safe_divide(frame["volume"], volume_mean)

    float_columns = frame.select_dtypes(include=["float64", "float32"]).columns
    frame[float_columns] = frame[float_columns].replace([np.inf, -np.inf], np.nan)
    return frame
