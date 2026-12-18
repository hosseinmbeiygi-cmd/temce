"""Temporal data splits that prevent look-ahead bias.

A naive ``X_train, X_test = X.iloc[:n], X.iloc[n:]`` split is unsafe when
``X`` contains features that depend on a rolling window crossing the cut.
For example, RSI at row ``n`` may use bars ``[n-13, n]``; if the model is
later evaluated at the same row in production, the RSI value will use a
future-looking window. We prevent this with two safeguards:

* ``purge_gap`` (rows): after the *training* end, drop the next ``purge_gap``
  rows. This guarantees that no rolling indicator trained on
  ``X_train[:, :, w]`` saw bar ``t`` in its window.
* ``embargo_gap`` (bars): before each test fold, drop the previous
  ``embargo_gap`` bars to prevent information leakage through the *target*.
  Embargoing the target matters when the target itself is a forward return
  (``y[i] = r_{i+h}``), or when a model was trained with an overlapping
  target definition.

The module exposes two pieces:

* :class:`TemporalTrainValTestSplit` \u2014 single split at fixed fractions,
  with purge + embargo.
* :func:`walk_forward_cv` \u2014 generator of ``(train_idx, test_idx)`` for
  rolling-origin back-testing, again with purge + embargo.

Both ``split()`` and ``walk_forward_cv()`` return integer ``numpy.ndarray``
indices so they are drop-in replacements for :class:`sklearn.model_selection.TimeSeriesSplit`.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass

import numpy as np

# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class TemporalSplitError(ValueError):
    """Raised when time series cannot be split under the requested constraints."""


# ---------------------------------------------------------------------------
# Single split (train / val / test)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TemporalIndices:
    """Integer-index mask for one temporal split."""

    train: np.ndarray
    val: np.ndarray
    test: np.ndarray | None = None

    def total(self) -> int:
        n = len(self.train) + len(self.val)
        if self.test is not None:
            n += len(self.test)
        return n

    def gap_between_train_and_val(self) -> int:
        """Number of rows discarded between train and val (purge + embargo)."""
        if len(self.train) == 0 or len(self.val) == 0:
            return 0
        return int(self.val[0]) - int(self.train[-1]) - 1

    def gap_between_val_and_test(self) -> int:
        if self.test is None or len(self.val) == 0 or len(self.test) == 0:
            return 0
        return int(self.test[0]) - int(self.val[-1]) - 1


class TemporalTrainValTestSplit:
    """Single temporal train/val(/test) split with purge + embargo.

    Parameters
    ----------
    train_frac, val_frac:
        Fractions of the input length, must sum to <= 1.0. The remainder is
        the test fraction.
    purge_gap:
        Number of bars dropped at the train/val boundary (and
        val/test boundary) to prevent rolling-window leakage.
    embargo_gap:
        Number of bars dropped at the val/test boundary to prevent target
        leakage. Symmetric to ``purge_gap`` but applied to the *forward*
        side of each test fold.

    Notes
    -----
    The split is *strict* \u2014 ``train_idx.max() + purge_gap < val_idx.min()``
    and ``val_idx.max() + embargo_gap < test_idx.min()``. If the resulting
    test fold would be empty the split raises :class:`TemporalSplitError`
    so callers cannot silently train on contaminated data.
    """

    def __init__(self, train_frac: float = 0.7, val_frac: float = 0.15, test_frac: float = 0.15,
                 purge_gap: int = 0, embargo_gap: int = 0) -> None:
        if train_frac <= 0 or val_frac <= 0:
            raise ValueError("train_frac and val_frac must be > 0")
        if train_frac + val_frac + (test_frac if test_frac else 0) > 1.0 + 1e-9:
            raise ValueError("train_frac + val_frac + test_frac must be <= 1.0")
        if purge_gap < 0 or embargo_gap < 0:
            raise ValueError("purge_gap / embargo_gap must be >= 0")
        self.train_frac = float(train_frac)
        self.val_frac = float(val_frac)
        self.test_frac = float(test_frac) if test_frac else 0.0
        self.purge_gap = int(purge_gap)
        self.embargo_gap = int(embargo_gap)

    def split(self, n: int) -> TemporalIndices:
        if n <= 0:
            raise TemporalSplitError("n must be > 0")

        train_end = int(np.floor(self.train_frac * n))
        val_end = int(train_end + np.ceil(self.val_frac * n))
        # Apply purge at every boundary
        val_start = train_end + self.purge_gap
        test_start = val_end + self.embargo_gap if self.test_frac > 0 else n

        # Floor indices to keep them valid
        val_end = min(val_end, n)
        test_start = min(test_start, n)
        if val_start >= val_end:
            raise TemporalSplitError(
                f"purge_gap ({self.purge_gap}) consumes the val fold "
                f"(train_end={train_end}, val_start={val_start}, val_end={val_end})"
            )
        if self.test_frac > 0:
            test_end = n
            if test_start >= test_end:
                raise TemporalSplitError(
                    f"embargo_gap ({self.embargo_gap}) consumes the test fold "
                    f"(test_start={test_start}, test_end={test_end})"
                )
            train_idx = np.arange(0, train_end, dtype=np.int64)
            val_idx = np.arange(val_start, val_end, dtype=np.int64)
            test_idx = np.arange(test_start, test_end, dtype=np.int64)
            return TemporalIndices(train=train_idx, val=val_idx, test=test_idx)

        train_idx = np.arange(0, train_end, dtype=np.int64)
        val_idx = np.arange(val_start, val_end, dtype=np.int64)
        return TemporalIndices(train=train_idx, val=val_idx)

    # sklearn-ish alias for symmetry with TimeSeriesSplit.split()
    def split_indices(self, n: int) -> Iterator[tuple[np.ndarray, np.ndarray]]:
        out = self.split(n)
        yield out.train, out.val
        if out.test is not None:
            yield out.val, out.test


# ---------------------------------------------------------------------------
# Walk-forward k-fold
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class WalkForwardFold:
    """One fold of walk-forward cross-validation."""

    fold: int
    train: np.ndarray
    test: np.ndarray
    purge_gap: int
    embargo_gap: int


def walk_forward_cv(n: int, n_splits: int = 5, test_size: int = 1,
                    purge_gap: int = 0, embargo_gap: int = 0,
                    expanding: bool = True,
                    min_train_size: int = 1) -> Iterator[WalkForwardFold]:
    """Yield ``(train_idx, test_idx)`` folds for rolling-origin CV.

    Parameters
    ----------
    n:
        Total number of bars.
    n_splits:
        Number of test folds to emit. Must be >= 1.
    test_size:
        Size of each test fold in bars. Defaults to 1 (one-step-ahead).
    purge_gap:
        Bars dropped between train and test on each side.
    embargo_gap:
        Bars dropped right *after* a test fold before the next training
        window begins.
    expanding:
        If ``True`` (default) the training set grows; if ``False`` it slides
        with a fixed width of ``min_train_size``.
    min_train_size:
        Minimum training fold width. Fold ``i``'s training window ends
        ``n_splits-i`` test folds before the end of the data; ``min_train_size``
        guards against degenerate folds.

    Yields
    ------
    :class:`WalkForwardFold`
    """
    if n < 2:
        raise TemporalSplitError("n must be >= 2")
    if n_splits < 1:
        raise TemporalSplitError("n_splits must be >= 1")
    if test_size < 1:
        raise TemporalSplitError("test_size must be >= 1")
    if purge_gap < 0 or embargo_gap < 0:
        raise TemporalSplitError("purge_gap / embargo_gap must be >= 0")
    if min_train_size < 1:
        raise TemporalSplitError("min_train_size must be >= 1")

    # Layout:
    #   [train (grows or slides)] [purge_gap] [test_size] [embargo_gap]
    #                       [repeat for each fold]
    # Test folds are placed at the very end of the series so the LAST fold
    # ends at row n-1 and the FIRST fold ends at n - (n_splits * step).
    step = test_size + purge_gap + embargo_gap
    if step <= 0:
        raise TemporalSplitError("step (test_size + purge + embargo) must be > 0")

    # First test fold sits at the end of the series.
    last_test_end = n
    last_test_start = last_test_end - test_size
    if last_test_start - purge_gap - min_train_size < 0:
        raise TemporalSplitError(
            f"Cannot fit {n_splits} folds with test_size={test_size}, "
            f"purge_gap={purge_gap}, embargo_gap={embargo_gap}, n={n}"
        )

    for fold in range(n_splits):
        test_start = last_test_start - fold * step
        test_end = test_start + test_size
        # End of train: strip purge_gap from the front of the test fold
        train_end = test_start - purge_gap
        if train_end < min_train_size:
            raise TemporalSplitError(
                f"Fold {fold}: train would have only {train_end} rows "
                f"(min_train_size={min_train_size})"
            )
        train_start = 0 if expanding else max(0, train_end - min_train_size)
        train_idx = np.arange(train_start, train_end, dtype=np.int64)
        test_idx = np.arange(test_start, test_end, dtype=np.int64)
        if np.intersect1d(train_idx, test_idx, assume_unique=False).size:
            raise TemporalSplitError(
                f"Fold {fold}: train/test indices overlap; check purge_gap"
            )
        yield WalkForwardFold(
            fold=fold,
            train=train_idx,
            test=test_idx,
            purge_gap=purge_gap,
            embargo_gap=embargo_gap,
        )


# ---------------------------------------------------------------------------
# Convenience: ensure non-overlap across an iterable of folds
# ---------------------------------------------------------------------------


def assert_no_overlap(folds: Sequence[WalkForwardFold]) -> None:
    """Assert that no bar index appears in two different folds."""

    seen: set[tuple[int, int]] = set()
    for fold in folds:
        for idx in fold.train:
            if ("train", int(idx)) in seen:
                raise AssertionError(f"bar {idx} appears in multiple folds (train)")
            seen.add(("train", int(idx)))
        for idx in fold.test:
            if ("test", int(idx)) in seen:
                raise AssertionError(f"bar {idx} appears in multiple folds (test)")
            seen.add(("test", int(idx)))
