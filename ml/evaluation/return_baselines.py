"""Held-out diagnostics for after-close next-observed-session return models."""
from __future__ import annotations

from typing import Any

import numpy as np


def _vector(values: Any) -> np.ndarray:
    values = np.asarray(values, dtype=float)
    if values.ndim == 2 and values.shape[1] == 1:
        values = values[:, 0]
    if values.ndim != 1 or values.size == 0 or not np.isfinite(values).all():
        raise ValueError("expected a non-empty vector of finite regression returns")
    return values


def compare_return_baselines(train_returns: Any, actual_returns: Any, predictions: Any) -> dict:
    """Compare with zero-return and frozen train-median, without fitting to holdout."""
    train = _vector(train_returns)
    actual = _vector(actual_returns)
    pred = _vector(predictions)
    if actual.shape != pred.shape:
        raise ValueError("prediction count does not equal holdout target count")

    median = float(np.median(train))

    def error_for(y, estimates):
        return float(np.mean(np.abs(y - estimates)))

    zero_mae = error_for(actual, 0.0)
    median_mae = error_for(actual, median)
    stronger = 0.0 if zero_mae <= median_mae else median
    baseline_mae = min(zero_mae, median_mae)
    model_mae = error_for(actual, pred)
    gain = 1 - model_mae / baseline_mae if baseline_mae > 0 else None
    half = len(actual) // 2
    wins_halves = half > 0 and all(
        error_for(y, p) < error_for(y, stronger)
        for y, p in ((actual[:half], pred[:half]), (actual[half:], pred[half:]))
    )
    return {
        "zero_return_mae": zero_mae,
        "train_median_return": median,
        "train_median_mae": median_mae,
        "model_mae": model_mae,
        "relative_mae_improvement": gain,
        "directional_accuracy": float(np.mean(np.sign(actual) == np.sign(pred))),
        "stronger_naive": "zero_return" if zero_mae <= median_mae else "train_median",
        "beats_stronger_naive_in_both_halves": wins_halves,
        "minimum_relative_improvement": 0.02,
        "demonstrated_skill": gain is not None and gain >= 0.02 and wins_halves,
    }
