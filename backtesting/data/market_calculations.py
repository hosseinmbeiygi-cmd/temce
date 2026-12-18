"""Backtest-facing adapter for the shared market-calculation core.

The adapter stays free of API schemas and database sessions so a backtest can
consume one date-indexed frame. All adjustment and indicator rules live in
``services.market_calculations``; this module only shapes the result for
signal/portfolio code.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import pandas as pd

from services.market_calculations.adjustment import compute_adjusted_ohlcv
from services.market_calculations.indicators import IndicatorConfig, compute_market_indicators

ADJUSTED_PRICE_COLUMNS = ("open_adj", "high_adj", "low_adj", "close_adj", "volume_adj")


@dataclass(frozen=True)
class BacktestMarketData:
    """Date-indexed adjusted bars and the indicators aligned to them."""

    bars: pd.DataFrame
    indicators: pd.DataFrame
    actions: pd.DataFrame
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def adjusted_prices(self) -> pd.DataFrame:
        """Return only the adjusted OHLCV columns, indexed by trade date."""
        return self.bars.reindex(columns=list(ADJUSTED_PRICE_COLUMNS)).copy()

    def feature_frame(self) -> pd.DataFrame:
        """Adjusted bars joined with every indicator not already present."""
        extra = [column for column in self.indicators.columns if column not in self.bars.columns]
        if not extra:
            return self.bars.copy()
        return self.bars.join(self.indicators.loc[:, extra], how="left")

    def returns(self, column: str = "close_adj") -> pd.Series:
        """Simple close-to-close returns from the chosen adjusted column."""
        if column not in self.bars.columns:
            return pd.Series(index=self.bars.index, dtype=float, name="return")
        series = self.bars[column].pct_change(fill_method=None)
        return series.rename("return")


def _last_bar_date(bars: pd.DataFrame) -> date:
    dates = pd.to_datetime(bars["date"], errors="coerce").dropna()
    if dates.empty:
        raise ValueError("bars must contain at least one valid date")
    return dates.max().date()


def _decision_date(bars: pd.DataFrame, as_of: date | None, end_date: date | None) -> date:
    max_date = _last_bar_date(bars)
    requested = as_of if as_of is not None else end_date
    return min(requested, max_date) if requested is not None else max_date


def _slice(frame: pd.DataFrame, start_date: date | None, end_date: date | None) -> pd.DataFrame:
    dates = pd.to_datetime(frame["date"]).dt.normalize()
    mask = pd.Series(True, index=frame.index)
    if start_date is not None:
        mask &= dates >= pd.Timestamp(start_date)
    if end_date is not None:
        mask &= dates <= pd.Timestamp(end_date)
    return frame.loc[mask].reset_index(drop=True)


def prepare_backtest_data(
    bars: pd.DataFrame,
    actions: pd.DataFrame | None = None,
    real_legal: pd.DataFrame | None = None,
    *,
    as_of: date | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    include_indicators: bool = True,
    strict: bool = True,
    config: IndicatorConfig | None = None,
) -> BacktestMarketData:
    """Prepare no-look-ahead adjusted bars and indicators for a backtest.

    Args:
        bars: Raw daily OHLCV with a ``date`` column.
        actions: Corporate-action ledger; events after the decision date are
            ignored even if the caller passes a later ``as_of``/``end_date``
            than the last observed bar.
        real_legal: Optional real/legal breakdown aligned by date.
        as_of: Explicit decision date. Defaults to ``end_date``, then to the
            last bar date.
        start_date / end_date: Output window. Adjustment and rolling windows
            are computed on the full input first, then sliced.
        include_indicators: Skip the indicator pass when only prices are needed.
        strict: Raise rather than silently skip an indefensible dividend.
        config: Indicator windows and smart-money thresholds.

    Returns:
        :class:`BacktestMarketData` with date-indexed frames.
    """
    if bars.empty:
        empty = pd.DataFrame(index=pd.DatetimeIndex([], name="date"))
        return BacktestMarketData(bars=empty, indicators=empty, actions=pd.DataFrame())

    settings = config or IndicatorConfig()
    decision_date = _decision_date(bars, as_of, end_date)
    action_frame = actions if actions is not None and len(actions) else None
    adjusted = compute_adjusted_ohlcv(bars, action_frame, as_of=decision_date, strict=strict)
    warnings = list(adjusted.warnings)

    indicator_frame: pd.DataFrame | None = None
    if include_indicators:
        breakdown = real_legal if real_legal is not None and len(real_legal) else None
        if breakdown is None:
            warnings.append("no real/legal breakdown rows; real/legal indicators are null")
        indicator_frame = compute_market_indicators(adjusted.frame, breakdown, settings)

    visible_bars = _slice(adjusted.frame, start_date, end_date).set_index("date")
    if indicator_frame is None:
        visible_indicators = pd.DataFrame(index=visible_bars.index)
    else:
        visible_indicators = _slice(indicator_frame, start_date, end_date).set_index("date")
    return BacktestMarketData(
        bars=visible_bars,
        indicators=visible_indicators,
        actions=adjusted.actions,
        warnings=tuple(warnings),
    )
