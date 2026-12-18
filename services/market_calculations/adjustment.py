"""Corporate-action-adjusted OHLCV calculation core.

Pure pandas/NumPy implementation. No database, HTTP or logging dependencies so
the same code can serve API reads and backtest data preparation.

Factor conventions (TSE practice, matching ``corporate_action_events``):

* ``capital_increase`` / ``bonus``: ``ratio`` is *new shares per old share - 1*
  (1.0 means a 100% capital increase). Price factor is ``1 / (1 + ratio)`` and
  the share-count/volume factor is ``1 + ratio``. This is the ratio-only
  convention stored in ``corporate_action_events``; a rights issue whose
  subscription price differs materially from the cum price needs a richer
  factor supplied by the caller.
* ``stock_split`` / ``reverse_split``: ``ratio`` is *shares after / shares
  before*. Price factor is ``1 / ratio``; volume factor is ``ratio``.
* ``dividend`` / ``cash_dividend``: ``dps`` is cash per share in Rial. Price
  factor is ``(last_close_before_ex_date - dps) / last_close_before_ex_date``.
  The reference close must be **strictly before** the ex-date; using the
  ex-date close (which is already ex-dividend) manufactures a fake return.

Prices on trade dates *before* an ex-date are multiplied by that event's
factor; the ex-date and every later bar stay raw. Events on the same ex-date
multiply. The cumulative factor for each bar is computed with a suffix product
and ``numpy.searchsorted``, giving O((bars + events) log events) work instead
of a per-bar scan.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date as date_type
from typing import Any

import numpy as np
import pandas as pd

PRICE_COLUMNS = ("open", "high", "low", "close")
REQUIRED_COLUMNS = (*PRICE_COLUMNS, "volume")

_CAPITAL_ACTIONS = frozenset({"capital_increase", "bonus"})
_SPLIT_ACTIONS = frozenset({"stock_split", "reverse_split"})
_DIVIDEND_ACTIONS = frozenset({"dividend", "cash_dividend"})
_ACTION_ALIASES = {
    "split": "stock_split",
    "stock_reverse_split": "reverse_split",
    "cash_dividend": "dividend",
}


class MarketCalculationError(ValueError):
    """Base class for invalid market-calculation inputs."""


class InvalidCorporateActionError(MarketCalculationError):
    """A corporate action cannot be turned into a defensible price factor."""


class InvalidOHLCVError(MarketCalculationError):
    """The OHLCV frame is missing, duplicated or numerically invalid."""


@dataclass(frozen=True)
class AdjustmentResult:
    """Adjusted bars plus the normalised event ledger and explicit warnings."""

    frame: pd.DataFrame
    actions: pd.DataFrame
    warnings: tuple[str, ...] = field(default_factory=tuple)


def _normalise_action_type(value: Any) -> str:
    action_type = str(value).strip().lower()
    action_type = _ACTION_ALIASES.get(action_type, action_type)
    if action_type in _CAPITAL_ACTIONS or action_type in _SPLIT_ACTIONS or action_type in _DIVIDEND_ACTIONS:
        return action_type
    raise InvalidCorporateActionError(f"unknown corporate action type: {value!r}")


def _as_timestamp(value: Any) -> pd.Timestamp:
    try:
        timestamp = pd.Timestamp(value)
    except (TypeError, ValueError) as exc:
        raise InvalidCorporateActionError(f"invalid corporate action date: {value!r}") from exc
    if timestamp.tzinfo is not None:
        # Preserve the wall-clock calendar date; a TSE ex-date is a local date.
        timestamp = timestamp.tz_localize(None)
    return timestamp.normalize()


def _normalise_actions(actions: pd.DataFrame | None) -> pd.DataFrame:
    columns = ["ex_date", "action_type", "ratio", "dps"]
    if actions is None or len(actions) == 0:
        return pd.DataFrame(columns=columns)
    if not isinstance(actions, pd.DataFrame):
        actions = pd.DataFrame(actions)
    missing = [column for column in ("ex_date", "action_type") if column not in actions.columns]
    if missing:
        raise InvalidCorporateActionError(f"corporate actions missing columns: {missing}")

    ratio = (
        pd.to_numeric(actions["ratio"], errors="coerce").astype("float64")
        if "ratio" in actions.columns
        else pd.Series(0.0, index=actions.index, dtype=float)
    )
    dps = (
        pd.to_numeric(actions["dps"], errors="coerce").astype("float64")
        if "dps" in actions.columns
        else pd.Series(0.0, index=actions.index, dtype=float)
    )
    ex_dates = pd.to_datetime(actions["ex_date"], errors="coerce")
    if getattr(ex_dates.dt, "tz", None) is not None:
        ex_dates = ex_dates.dt.tz_localize(None)
    normalised = pd.DataFrame(
        {
            "ex_date": ex_dates.dt.normalize(),
            "action_type": actions["action_type"].map(_normalise_action_type),
            "ratio": ratio.to_numpy(dtype=float),
            "dps": dps.to_numpy(dtype=float),
        },
        index=actions.index,
    )
    if normalised["ex_date"].isna().any():
        raise InvalidCorporateActionError("corporate action ex_date is not a valid date")
    if normalised["ratio"].isna().any():
        raise InvalidCorporateActionError("corporate action ratio is not numeric")
    if normalised["dps"].isna().any():
        raise InvalidCorporateActionError("corporate action dps is not numeric")
    if not np.isfinite(normalised["ratio"].to_numpy(dtype=float)).all():
        raise InvalidCorporateActionError("corporate action ratio must be finite")
    if not np.isfinite(normalised["dps"].to_numpy(dtype=float)).all():
        raise InvalidCorporateActionError("corporate action dps must be finite")
    if (normalised["dps"] < 0).any():
        raise InvalidCorporateActionError("corporate action dps must be non-negative")
    normalised["ratio"] = normalised["ratio"].astype(float)
    normalised["dps"] = normalised["dps"].astype(float)
    return normalised.sort_values(["ex_date", "action_type"], kind="stable").reset_index(drop=True)


def _normalise_bars(bars: pd.DataFrame) -> pd.DataFrame:
    if not isinstance(bars, pd.DataFrame):
        raise InvalidOHLCVError("bars must be a pandas DataFrame")
    frame = bars.copy()
    if "date" not in frame.columns:
        if isinstance(frame.index, pd.DatetimeIndex):
            frame = frame.reset_index(names="date")
        else:
            raise InvalidOHLCVError("bars must have a 'date' column or a DatetimeIndex")
    missing = [column for column in REQUIRED_COLUMNS if column not in frame.columns]
    if missing:
        raise InvalidOHLCVError(f"OHLCV frame missing columns: {missing}")

    dates = pd.to_datetime(frame["date"], errors="coerce")
    if dates.isna().any():
        raise InvalidOHLCVError("OHLCV date column contains invalid timestamps")
    if getattr(dates.dt, "tz", None) is not None:
        dates = dates.dt.tz_localize(None)
    frame["date"] = dates.dt.normalize()
    if frame["date"].duplicated().any():
        duplicates = frame.loc[frame["date"].duplicated(), "date"].dt.strftime("%Y-%m-%d").head(5).tolist()
        raise InvalidOHLCVError(f"OHLCV frame has duplicate trade dates: {duplicates}")

    for column in REQUIRED_COLUMNS:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
        if frame[column].isna().any():
            raise InvalidOHLCVError(f"OHLCV column {column!r} contains non-numeric/NaN values")
        if (frame[column] < 0).any():
            raise InvalidOHLCVError(f"OHLCV column {column!r} contains negative values")
    if (frame["high"] < frame["low"]).any():
        raise InvalidOHLCVError("OHLCV high is below low on at least one bar")

    frame = frame.sort_values("date", kind="stable").reset_index(drop=True)
    return frame


def _one_day_factor(
    action_type: str,
    ratio: float,
    dps: float,
    prior_close: float | None,
    ex_date: pd.Timestamp,
    *,
    strict: bool,
    warnings: list[str],
) -> tuple[float, float]:
    """Return ``(price_factor, volume_factor)`` for one event."""
    if action_type in _CAPITAL_ACTIONS:
        if ratio <= -1.0:
            raise InvalidCorporateActionError(
                f"{action_type} on {ex_date.date()} has ratio {ratio}; 1 + ratio must be positive"
            )
        return 1.0 / (1.0 + ratio), 1.0 + ratio
    if action_type in _SPLIT_ACTIONS:
        if ratio <= 0.0:
            raise InvalidCorporateActionError(f"{action_type} on {ex_date.date()} has non-positive ratio {ratio}")
        return 1.0 / ratio, ratio
    if dps <= 0.0:
        return 1.0, 1.0
    if prior_close is None or not np.isfinite(prior_close) or prior_close <= 0.0:
        message = f"dividend on {ex_date.date()} has no positive prior close; factor left at 1.0"
        if strict:
            raise InvalidCorporateActionError(message)
        warnings.append(message)
        return 1.0, 1.0
    if dps >= prior_close:
        message = f"dividend on {ex_date.date()} has dps {dps} >= prior close {prior_close}; factor left at 1.0"
        if strict:
            raise InvalidCorporateActionError(message)
        warnings.append(message)
        return 1.0, 1.0
    return (prior_close - dps) / prior_close, 1.0


def _event_factors(
    actions: pd.DataFrame,
    bar_dates: np.ndarray,
    close: np.ndarray,
    *,
    strict: bool,
    warnings: list[str],
) -> tuple[pd.DataFrame, np.ndarray, pd.DataFrame]:
    if actions.empty:
        grouped = pd.DataFrame(columns=["ex_date", "price_factor", "volume_factor"])
        return actions.assign(price_factor=[], volume_factor=[]), np.array([], dtype="datetime64[ns]"), grouped

    price_factors: list[float] = []
    volume_factors: list[float] = []
    for row in actions.itertuples(index=False):
        ex_date = pd.Timestamp(row.ex_date)
        # The dividend reference is the last priced bar strictly before the ex-date.
        position = int(np.searchsorted(bar_dates, ex_date.to_datetime64(), side="left")) - 1
        prior_close = float(close[position]) if position >= 0 else None
        price_factor, volume_factor = _one_day_factor(
            row.action_type,
            float(row.ratio),
            float(row.dps),
            prior_close,
            ex_date,
            strict=strict,
            warnings=warnings,
        )
        price_factors.append(price_factor)
        volume_factors.append(volume_factor)

    events = actions.assign(
        price_factor=np.asarray(price_factors, dtype=float),
        volume_factor=np.asarray(volume_factors, dtype=float),
    )
    grouped = (
        events.groupby("ex_date", sort=True)
        .agg(price_factor=("price_factor", "prod"), volume_factor=("volume_factor", "prod"))
        .reset_index()
    )
    return events, grouped["ex_date"].to_numpy(dtype="datetime64[ns]"), grouped


def _suffix_factor(
    bar_dates: np.ndarray,
    event_dates: np.ndarray,
    factors: np.ndarray,
) -> np.ndarray:
    """Product of factors for events strictly after each bar date."""
    if len(event_dates) == 0:
        return np.ones(len(bar_dates), dtype=float)
    suffix = np.cumprod(factors[::-1])[::-1]
    # side='right' skips every event on the bar's own date: the ex-date bar is raw.
    index = np.asarray(np.searchsorted(event_dates, bar_dates, side="right"), dtype=np.intp)
    result: np.ndarray = np.ones(len(bar_dates), dtype=float)
    mask = index < len(event_dates)
    result[mask] = suffix[index[mask]]
    return result


def compute_adjusted_ohlcv(
    bars: pd.DataFrame,
    actions: pd.DataFrame | None = None,
    *,
    as_of: date_type | pd.Timestamp | str | None = None,
    strict: bool = True,
) -> AdjustmentResult:
    """Adjust an OHLCV frame for corporate actions.

    Args:
        bars: Cleaned daily OHLCV frame, oldest or newest first; a ``date``
            column (or DatetimeIndex) is required.
        actions: Corporate-action ledger with ``ex_date``, ``action_type`` and
            optional ``ratio`` / ``dps``.
        as_of: If supplied, actions with ``ex_date > as_of`` are ignored. Use
            the backtest's decision date to prevent look-ahead.
        strict: Raise on a dividend whose prior close cannot support its DPS.
            When false, the event is skipped with an explicit warning.

    Returns:
        :class:`AdjustmentResult` with raw + adjusted OHLC, per-bar
        ``price_factor`` / ``volume_factor`` and the normalised event ledger.
    """
    frame = _normalise_bars(bars)
    action_frame = _normalise_actions(actions)
    warnings: list[str] = []

    if not action_frame.empty and as_of is not None:
        cutoff = _as_timestamp(as_of)
        action_frame = action_frame.loc[action_frame["ex_date"] <= cutoff].reset_index(drop=True)

    if frame.empty:
        # No bar can supply a dividend reference close; keep the event ledger
        # shape stable without pretending a factor was computed.
        ledger = action_frame.assign(price_factor=np.nan, volume_factor=np.nan)
        return AdjustmentResult(
            frame=frame.assign(
                price_factor=[], volume_factor=[], open_adj=[], high_adj=[], low_adj=[], close_adj=[], volume_adj=[]
            ),
            actions=ledger,
            warnings=tuple(warnings),
        )

    bar_dates = frame["date"].to_numpy(dtype="datetime64[ns]")
    events, event_dates, grouped = _event_factors(
        action_frame,
        bar_dates,
        frame["close"].to_numpy(dtype=float),
        strict=strict,
        warnings=warnings,
    )
    price_factors = _suffix_factor(bar_dates, event_dates, grouped["price_factor"].to_numpy(dtype=float))
    volume_factors = _suffix_factor(bar_dates, event_dates, grouped["volume_factor"].to_numpy(dtype=float))

    frame["price_factor"] = price_factors
    frame["volume_factor"] = volume_factors
    for column in PRICE_COLUMNS:
        frame[f"{column}_adj"] = frame[column].to_numpy(dtype=float) * price_factors
    frame["volume_adj"] = frame["volume"].to_numpy(dtype=float) * volume_factors

    return AdjustmentResult(frame=frame, actions=events, warnings=tuple(warnings))


def cumulative_price_factors(
    bars: pd.DataFrame,
    actions: pd.DataFrame | None = None,
    *,
    as_of: date_type | pd.Timestamp | str | None = None,
    strict: bool = True,
) -> pd.Series:
    """Convenience accessor: cumulative price factor indexed by trade date."""
    result = compute_adjusted_ohlcv(bars, actions, as_of=as_of, strict=strict)
    return pd.Series(result.frame["price_factor"].to_numpy(), index=result.frame["date"], name="price_factor")
