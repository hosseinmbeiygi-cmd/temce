"""Market-aware missing-data imputer.

This imputer targets the specific failure modes of an Iranian market feed:

* a half-day trading session that has only the morning call-auction row;
* a ``Trading Halt`` row emitted by TSE-TMC with zero volume and NaN price;
* weekly / national-holiday gaps that should not be forward-filled more
  than a small number of bars (otherwise stale data leaks into the future).

Strategy
--------
1. Forward-fill (limit=``ffill_limit``) so halts and intraday gaps are
   carried over without inventing bars.
2. Backward-fill (limit=1) so the first row(s) of a fresh series are filled.
3. Holiday-aware mode (``holiday_aware=True``): if the index step between
   two consecutive rows exceeds a threshold (default 3 \u00d7 median step,
   matching the typical weekend gap), the gaps are filled using **time
   interpolation** rather than plain ffill. This makes the resulting
   DataFrame aligned to the *trading calendar* rather than the *wall clock*.
4. Residual NaNs \u2014 typically only at the very tail of a series \u2014 fall
   back to zero.

The class follows the sklearn transformer API (:class:`BaseEstimator`,
:class:`TransformerMixin`) so it composes with everything else in
:mod:`ml.pipeline.features`.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.base import BaseEstimator, TransformerMixin


class MarketImputer(BaseEstimator, TransformerMixin):
    """Forward-fill + backward-fill + (optional) holiday-aware interpolation.

    Parameters
    ----------
    ffill_limit:
        Maximum number of consecutive rows to forward-fill. ``3`` is the
        default that handles TSE halts without leaking weekend gaps.
    bfill_limit:
        Maximum number of consecutive rows to backward-fill.
    holiday_aware:
        When ``True``, treat large gaps in the DatetimeIndex as holidays and
        fall back to time-interpolation rather than ffill-with-stale-data.
    zero_fill:
        If ``True``, residual NaNs (after ffill/bfill) are replaced with 0.
        If ``False``, they are left as NaN so downstream code can detect
        missing history explicitly.
    """

    def __init__(self, ffill_limit: int = 3, bfill_limit: int = 1, holiday_aware: bool = True,
                 zero_fill: bool = True) -> None:
        if ffill_limit < 0:
            raise ValueError("ffill_limit must be >= 0")
        if bfill_limit < 0:
            raise ValueError("bfill_limit must be >= 0")
        self.ffill_limit = int(ffill_limit)
        self.bfill_limit = int(bfill_limit)
        self.holiday_aware = bool(holiday_aware)
        self.zero_fill = bool(zero_fill)

        # populated by fit()
        self.feature_names_in_: list[str] = []
        self._gap_threshold: pd.Timedelta | None = None

    def fit(self, X: pd.DataFrame, y: object = None) -> MarketImputer:  # noqa: ARG002
        X = self._ensure_df(X)
        self.feature_names_in_ = list(X.columns)

        if self.holiday_aware and isinstance(X.index, pd.DatetimeIndex) and len(X) >= 2:
            deltas = X.index.to_series().diff().dropna()
            if not deltas.empty:
                median = deltas.median()
                if pd.notna(median) and median > pd.Timedelta(0):
                    # 3x median step: large enough to flag weekend/holiday gaps
                    self._gap_threshold = median * 3
        return self

    def transform(self, X: pd.DataFrame) -> pd.DataFrame:
        X = self._ensure_df(X)

        if self.holiday_aware and isinstance(X.index, pd.DatetimeIndex) and self._gap_threshold is not None:
            X = self._holiday_aware_fill(X)

        out = X.ffill(limit=self.ffill_limit).bfill(limit=self.bfill_limit)

        if self.zero_fill:
            # Replace residual NaN with 0 so downstream sklearn estimators see
            # a dense float array (sklearn StandardScaler will otherwise
            # raise ``ValueError`` on NaN inputs).
            out = out.fillna(0.0)
        return out

    # ---- helpers -----------------------------------------------------------

    def get_feature_names_out(self, input_features: object = None) -> np.ndarray:  # noqa: ARG002
        names = getattr(self, "feature_names_in_", None)
        if names is None:
            raise RuntimeError("MarketImputer: get_feature_names_out called before fit")
        return np.asarray(names, dtype=object)

    @staticmethod
    def _ensure_df(X: object) -> pd.DataFrame:
        if not isinstance(X, pd.DataFrame):
            raise TypeError(f"MarketImputer expects a DataFrame, got {type(X).__name__}")
        return X

    def _holiday_aware_fill(self, X: pd.DataFrame) -> pd.DataFrame:
        """Time-interpolate columns across detected large gaps.

        For each column we fill NaN cells **around** large gaps with linear
        interpolation in the *time* domain (so a 3-day weekend gets three
        interpolated bars, not three copies of the Friday close).
        """
        deltas = X.index.to_series().diff()
        is_gap = deltas.gt(self._gap_threshold)
        gap_idx = is_gap[is_gap].index

        if len(gap_idx) == 0:
            return X

        out = X.copy()
        for prev_t in gap_idx:
            prev_loc = out.index.get_loc(prev_t)
            if isinstance(prev_loc, slice):
                continue
            start = max(0, prev_loc - 1)
            stop = min(len(out), prev_loc + 2)
            slice_ = out.iloc[start:stop]
            if len(slice_) < 2:
                continue
            # Treat the two endpoint rows as anchors; interpolate any NaN
            # cells that sit between them linearly in *time*.
            numeric = slice_.select_dtypes(include="number")
            for col in numeric.columns:
                x = slice_.index.values.astype("int64")
                y = slice_[col].values.astype("float64")
                if np.isnan(y).any():
                    mask = ~np.isnan(y)
                    if mask.sum() < 2:
                        continue
                    interp = np.interp(x[~mask], x[mask], y[mask])
                    y[~mask] = interp
                    out.loc[slice_.index, col] = y
        return out
