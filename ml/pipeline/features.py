"""Financial-feature sklearn-compatible transformers.

Every transformer in this module follows the same conventions:

* Subclass of :class:`sklearn.base.BaseEstimator` and
  :class:`sklearn.base.TransformerMixin`.
* ``fit`` is a no-op (these features are pure functions of ``X``).
* ``transform`` accepts a ``pandas.DataFrame`` and returns a
  ``pandas.DataFrame`` whose index matches the input.
* Each output column is ``shift(1)``-ed before being returned, so the value
  at row ``t`` depends only on bars ``< t``. This is the anti-intrabar-leak
  invariant the wider codebase enforces (see
  :mod:`ml.features.technical_features`).
* Output columns are deterministically prefixed so two instances of the
  same transformer (e.g. RSI over 14 and 28 bars) don't collide.

Mathematical references are at the top of each class docstring so they can
be checked against textbooks in unit tests.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

import numpy as np
import pandas as pd
from sklearn.base import BaseEstimator, TransformerMixin

# ---------------------------------------------------------------------------
# Base class
# ---------------------------------------------------------------------------


class FrameTransformer(BaseEstimator, TransformerMixin):
    """Base for DataFrame-in / DataFrame-out transformers.

    Stores ``feature_prefix``, ``feature_names_out_`` and parameter state
    via sklearn's ``__init__`` conventions so the class round-trips through
    :func:`sklearn.base.clone` and :func:`joblib.dump`.
    """

    # Subclasses override this list with their output column names.
    output_columns: tuple[str, ...] = ()

    def __init__(self, feature_prefix: str = "") -> None:
        self.feature_prefix = feature_prefix

    # sklearn needs get_params / set_params \u2014 BaseEstimator provides them
    # automatically because we only assign plain Python types in __init__.
    def fit(self, X: pd.DataFrame, y: object = None) -> FrameTransformer:  # noqa: D401, ARG002
        """No-op fit \u2014 these features are stateless functions of X."""
        # Record output column names so get_feature_names_out works after fit
        self.feature_names_out_: tuple[str, ...] = tuple(self._output_columns(X))
        return self

    def transform(self, X: pd.DataFrame) -> pd.DataFrame:
        """Apply the transformation; subclasses override the inner logic."""
        raise NotImplementedError

    # ---- sklearn API helpers ------------------------------------------------

    def get_feature_names_out(self, input_features: Iterable[str] | None = None) -> np.ndarray:  # noqa: ARG002
        names = getattr(self, "feature_names_out_", None)
        if names is None:
            raise RuntimeError(
                f"{self.__class__.__name__}: get_feature_names_out() called before fit_transform()"
            )
        return np.asarray(names, dtype=object)

    def _shift_for_no_leak(self, df: pd.DataFrame) -> pd.DataFrame:
        """Apply anti-intrabar-leak shift to all output columns.

        Indicator at ``t`` is exposed as input row ``t+1`` (i.e., returned
        column is ``shifted by 1``). This matches the wider project's policy
        documented at ``ml.features.technical_features`` and prevents the model
        from being trained on features that could only be computed AFTER the
        bar closed in live trading.
        """
        out = df.copy()
        cols = [c for c in out.columns if c in self.output_columns]
        if cols:
            out[cols] = out[cols].shift(1)
            out[cols] = out[cols].fillna(0.0)
        return out

    def _output_columns(self, X: pd.DataFrame) -> list[str]:
        if not self.output_columns:
            return []
        prefix = self.feature_prefix + "_" if self.feature_prefix else ""
        return [f"{prefix}{c}" for c in self.output_columns]

    @staticmethod
    def _resolve_col(df: pd.DataFrame, candidates: Sequence[str]) -> str:
        """Return the first column name from ``candidates`` that exists in ``df``.

        Raises ``KeyError`` otherwise so we never silently default to NaN.
        """
        for name in candidates:
            if name in df.columns:
                return name
        raise KeyError(
            f"Column not found; expected one of {list(candidates)}, got {list(df.columns)}"
        )


# ---------------------------------------------------------------------------
# Returns
# ---------------------------------------------------------------------------


class LogReturns(FrameTransformer):
    """Log returns at multiple horizons.

    .. math::

        r^{(h)}_t = \\ln\\left( \\frac{p_t}{p_{t-h}} \\right)

    shifted by 1 to satisfy anti-intrabar-leak.
    """

    output_columns = tuple(f"logret_{h}" for h in (1, 5, 10))  # patched in __init__

    def __init__(self, horizons: Sequence[int] = (1, 5, 10), price_col: str = "close",
                 feature_prefix: str = "ret") -> None:
        self.horizons = tuple(int(h) for h in horizons)
        self.price_col = price_col
        self.feature_prefix = feature_prefix
        self.output_columns = tuple(f"h{h}" for h in self.horizons)

    def transform(self, X: pd.DataFrame) -> pd.DataFrame:
        price = X[self._resolve_col(X, (self.price_col, "price_close", "adj_close"))]
        out = pd.DataFrame(index=X.index)
        prefix = self.feature_prefix + "_" if self.feature_prefix else ""
        for h, col in zip(self.horizons, self.output_columns, strict=True):
            # r_t = ln(p_t / p_{t-h}); the shift(1) is applied below
            out[col] = np.log(price / price.shift(h))
        out.columns = [f"{prefix}{c}" for c in out.columns]
        self.output_columns = tuple(out.columns)  # keep feature_names_out correct
        return self._shift_for_no_leak(out)


# ---------------------------------------------------------------------------
# Rolling volatility
# ---------------------------------------------------------------------------


class RollingVolatility(FrameTransformer):
    """Rolling standard deviation of 1-bar log returns (annualisation optional).

    .. math::

        \\sigma_t = \\sqrt{\\frac{1}{w-1}\\sum_{i=t-w+1}^{t}(r_i - \\bar r)^2}

    ``w`` is the rolling-window size in bars.

    Parameters
    ----------
    window:
        Lookback in bars (defaults to 20 \u2248 1 trading month in TSE).
    ddof:
        Delta-degrees-of-freedom passed to :func:`numpy.std`. Use ``ddof=1``
        to match ``pandas.Series.rolling().std()`` (sample std).
    annualisation_factor:
        Multiply the std by ``sqrt(factor)`` to convert to annualised
        volatility. Pass ``None`` (default) to keep raw-period std.
    """

    output_columns = ("vol",)

    def __init__(self, window: int = 20, ddof: int = 1, annualisation_factor: float | None = None,
                 price_col: str = "close", feature_prefix: str = "vol") -> None:
        if window < 2:
            raise ValueError("window must be >= 2")
        self.window = int(window)
        self.ddof = int(ddof)
        self.annualisation_factor = annualisation_factor
        self.price_col = price_col
        self.feature_prefix = feature_prefix
        self.output_columns = (f"w{self.window}",)

    def transform(self, X: pd.DataFrame) -> pd.DataFrame:
        price = X[self._resolve_col(X, (self.price_col, "price_close", "adj_close"))]
        ret = np.log(price / price.shift(1))
        if self.ddof not in (0, 1):
            raise ValueError("ddof must be 0 (population) or 1 (sample)")
        vol = ret.rolling(self.window, min_periods=self.window).std(ddof=self.ddof)
        if self.annualisation_factor is not None and self.annualisation_factor > 0:
            vol = vol * float(np.sqrt(self.annualisation_factor))
        prefix = self.feature_prefix + "_" if self.feature_prefix else ""
        col = f"{prefix}{self.output_columns[0]}"
        out = pd.DataFrame({col: vol}, index=X.index)
        self.output_columns = (col,)
        return self._shift_for_no_leak(out)


# ---------------------------------------------------------------------------
# RSI (Wilder)
# ---------------------------------------------------------------------------


class RelativeStrengthIndex(FrameTransformer):
    """Relative Strength Index (Wilder's smoothing).

    .. math::

        \\text{RSI}_t = 100 - \\frac{100}{1 + RS_t}

    where :math:`RS_t = \\frac{\\bar G_t^{(w)}}{\\bar L_t^{(w)}}`, the ratio of
    the average gain to the average loss over ``w`` bars. Wilder's smoothing
    uses an EMA-like recurrence equivalent to:

    .. math::

        \\bar G_t = \\bar G_{t-1} \\cdot \\frac{w-1}{w} + \\max(G_t, 0)

    This is implemented by ``ewm(alpha=1/w, adjust=False)`` for numerical
    parity with ta-lib / ta.
    """

    output_columns = ("rsi",)

    def __init__(self, window: int = 14, price_col: str = "close",
                 feature_prefix: str = "rsi") -> None:
        if window < 2:
            raise ValueError("window must be >= 2")
        self.window = int(window)
        self.price_col = price_col
        self.feature_prefix = feature_prefix
        self.output_columns = (f"w{self.window}",)

    def transform(self, X: pd.DataFrame) -> pd.DataFrame:
        price = X[self._resolve_col(X, (self.price_col, "price_close", "adj_close"))]
        delta = price.diff()
        gain = delta.clip(lower=0.0)
        loss = (-delta).clip(lower=0.0)
        # Wilder smoothing \u2248 ewm(alpha=1/w, adjust=False)
        avg_gain = gain.ewm(alpha=1.0 / self.window, adjust=False, min_periods=self.window).mean()
        avg_loss = loss.ewm(alpha=1.0 / self.window, adjust=False, min_periods=self.window).mean()
        rs = avg_gain / avg_loss.replace(0.0, np.nan)
        rsi = 100.0 - (100.0 / (1.0 + rs))
        # convention: 100 if avg_loss is exactly 0 (all gains), 0 if all losses
        rsi = rsi.where(~(avg_loss == 0.0), 100.0)
        rsi = rsi.where(~(avg_gain == 0.0), 0.0)
        prefix = self.feature_prefix + "_" if self.feature_prefix else ""
        col = f"{prefix}{self.output_columns[0]}"
        out = pd.DataFrame({col: rsi}, index=X.index)
        self.output_columns = (col,)
        return self._shift_for_no_leak(out)


# ---------------------------------------------------------------------------
# Order book imbalance (Level-2 / queue imbalance proxy)
# ---------------------------------------------------------------------------


class OrderBookImbalance(FrameTransformer):
    """Top-of-book imbalance (OBI).

    For each bar we expect either best-bid and best-ask volume snapshots
    (Level-2) OR aggregate buy/sell queue sizes. Default columns:

    * ``bid_volume``  \u2014 resting buy-side volume
    * ``ask_volume``  \u2014 resting sell-side volume

    .. math::

        \\text{OBI}_t = \\frac{B_t - A_t}{B_t + A_t}, \\quad \\text{OBI}_t \\in [-1, 1]

    Returns 0 when ``B + A == 0`` (closed book or data glitch).
    """

    output_columns = ("obi",)

    def __init__(self, bid_col: str = "bid_volume", ask_col: str = "ask_volume",
                 feature_prefix: str = "obi") -> None:
        self.bid_col = bid_col
        self.ask_col = ask_col
        self.feature_prefix = feature_prefix
        self.output_columns = ("obi",)

    def transform(self, X: pd.DataFrame) -> pd.DataFrame:
        bid = X[self._resolve_col(X, (self.bid_col,))]
        ask = X[self._resolve_col(X, (self.ask_col,))]
        total = bid.fillna(0.0) + ask.fillna(0.0)
        with np.errstate(divide="ignore", invalid="ignore"):
            obi = (bid.fillna(0.0) - ask.fillna(0.0)) / total.replace(0.0, np.nan)
        obi = obi.where(total > 0.0, 0.0).clip(-1.0, 1.0)
        prefix = self.feature_prefix + "_" if self.feature_prefix else ""
        col = f"{prefix}obi"
        out = pd.DataFrame({col: obi}, index=X.index)
        self.output_columns = (col,)
        return self._shift_for_no_leak(out)


# ---------------------------------------------------------------------------
# Buyer / Seller power index
# ---------------------------------------------------------------------------


class BuyerSellerPowerIndex(FrameTransformer):
    """Buyer-to-Seller Power Index.

    Requires an executed-trade feed with buy vs sell filled volume
    (Iranian broker ``Type = Buy`` / ``Type = Sell`` fields, or a tick
    classifier output).

    .. math::

        \\text{BSPI}_t = \\frac{V^{buy}_t - V^{sell}_t}{V^{buy}_t + V^{sell}_t}

    where :math:`V^{buy}_t + V^{sell}_t` is the bar's total executed volume.
    """

    output_columns = ("bspi",)

    def __init__(self, buy_col: str = "buy_volume", sell_col: str = "sell_volume",
                 feature_prefix: str = "bspi") -> None:
        self.buy_col = buy_col
        self.sell_col = sell_col
        self.feature_prefix = feature_prefix
        self.output_columns = ("bspi",)

    def transform(self, X: pd.DataFrame) -> pd.DataFrame:
        buy = X[self._resolve_col(X, (self.buy_col,))]
        sell = X[self._resolve_col(X, (self.sell_col,))]
        total = buy.fillna(0.0) + sell.fillna(0.0)
        with np.errstate(divide="ignore", invalid="ignore"):
            bspi = (buy.fillna(0.0) - sell.fillna(0.0)) / total.replace(0.0, np.nan)
        bspi = bspi.where(total > 0.0, 0.0).clip(-1.0, 1.0)
        prefix = self.feature_prefix + "_" if self.feature_prefix else ""
        col = f"{prefix}bspi"
        out = pd.DataFrame({col: bspi}, index=X.index)
        self.output_columns = (col,)
        return self._shift_for_no_leak(out)


# ---------------------------------------------------------------------------
# Liquidity shock
# ---------------------------------------------------------------------------


class LiquidityShock(FrameTransformer):
    """Liquidity shock indicator.

    Defined as the z-score of the bar's "volume-impact" proxy
    ``I_t = V_t \\cdot |r_t|`` where ``V_t`` is total traded volume and
    ``r_t`` is the 1-bar log return. The z-score is rolling with window
    ``w`` so the metric is comparable across regimes.

    .. math::

        S_t = \\frac{I_t - \\mu^{(w)}_I}{\\sigma^{(w)}_I}

    A positive value above 2 typically indicates an unusual volume/return
    co-movement \u2014 the classic signature of a liquidity event.
    """

    output_columns = ("shock",)

    def __init__(self, window: int = 30, volume_col: str = "volume", price_col: str = "close",
                 feature_prefix: str = "shock") -> None:
        if window < 3:
            raise ValueError("window must be >= 3 to get a meaningful std")
        self.window = int(window)
        self.volume_col = volume_col
        self.price_col = price_col
        self.feature_prefix = feature_prefix
        self.output_columns = (f"w{self.window}",)

    def transform(self, X: pd.DataFrame) -> pd.DataFrame:
        price = X[self._resolve_col(X, (self.price_col, "price_close", "adj_close"))]
        vol = X[self._resolve_col(X, (self.volume_col, "trade_volume", "value"))]
        ret = np.log(price / price.shift(1)).abs()
        impact = vol.fillna(0.0) * ret.fillna(0.0)
        mu = impact.rolling(self.window, min_periods=self.window).mean()
        sd = impact.rolling(self.window, min_periods=self.window).std(ddof=1)
        with np.errstate(divide="ignore", invalid="ignore"):
            z = (impact - mu) / sd.replace(0.0, np.nan)
        z = z.fillna(0.0).clip(-10.0, 10.0)
        prefix = self.feature_prefix + "_" if self.feature_prefix else ""
        col = f"{prefix}{self.output_columns[0]}"
        out = pd.DataFrame({col: z}, index=X.index)
        self.output_columns = (col,)
        return self._shift_for_no_leak(out)
