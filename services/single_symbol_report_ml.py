"""Auditable directional baseline for a single instrument's observed sessions."""

from __future__ import annotations

import math
from datetime import date, datetime
from typing import Any

_LOOKBACKS = (1, 5, 20)
_MIN_TRAIN = 120
_MIN_TEST = 40
_MIN_PER_CLASS = 5
_FEATURE_NAMES = ("log_return_1", "log_return_5", "log_return_20")


def _parse_day(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        result = date.fromisoformat(value)
        if value == result.isoformat():
            return result
    raise ValueError("date must be a Gregorian ISO date")


def _parse(rows: list[dict]) -> tuple[list[date], list[float]]:
    days: list[date] = []
    closes: list[float] = []
    for row in rows:
        day = _parse_day(row["date"])
        value = row["close"]
        if isinstance(value, (bool, str, bytes)):
            raise ValueError("close must be numeric")
        close = float(value)
        if not math.isfinite(close) or close <= 0:
            raise ValueError("close must be positive and finite")
        if days and day <= days[-1]:
            raise ValueError("dates must be unique and strictly increasing")
        days.append(day)
        closes.append(close)
    return days, closes


def _features(log_prices: list[float], index: int) -> tuple[float, ...]:
    return tuple(log_prices[index] - log_prices[index - lag] for lag in _LOOKBACKS)


def _sigmoid(value: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-35.0, min(35.0, value))))


def _fit(samples: list[tuple[tuple[float, ...], int]]):
    n = len(samples)
    means = tuple(sum(x[j] for x, _ in samples) / n for j in range(len(_LOOKBACKS)))
    scales = tuple(
        math.sqrt(sum((x[j] - mean) ** 2 for x, _ in samples) / n) or 1.0
        for j, mean in enumerate(means)
    )
    def scaled(x):
        return (1.0,) + tuple(max(-8.0, min(8.0, (v - mu) / s))
                              for v, mu, s in zip(x, means, scales, strict=True))

    normalized = [(scaled(x), y) for x, y in samples]
    weights = [0.0] * (len(_LOOKBACKS) + 1)
    for _ in range(250):
        gradient = [0.0] * len(weights)
        for x, y in normalized:
            error = _sigmoid(sum(w * v for w, v in zip(weights, x, strict=True))) - y
            for j, v in enumerate(x):
                gradient[j] += error * v
        for j in range(len(weights)):
            penalty = 0.02 * weights[j] if j else 0.0
            weights[j] -= 0.05 * (gradient[j] / n + penalty)

    def predict(x):
        return _sigmoid(sum(w * v for w, v in zip(weights, scaled(x), strict=True)))

    return predict


def _scores(labels: list[int], probabilities: list[float]) -> dict:
    positives = sum(labels)
    negatives = len(labels) - positives
    predicted = [int(p > 0.5) for p in probabilities]
    correct_up = sum(y == p == 1 for y, p in zip(labels, predicted, strict=True))
    correct_not_up = sum(y == p == 0 for y, p in zip(labels, predicted, strict=True))
    return {
        "accuracy": (correct_up + correct_not_up) / len(labels),
        "balanced_accuracy": (
            (correct_up / positives + correct_not_up / negatives) / 2
            if positives and negatives else None
        ),
        "brier_score": sum((p - y) ** 2 for y, p in zip(labels, probabilities, strict=True)) / len(labels),
    }


def run_baseline_ml(rows: list[dict]) -> dict:
    """Compare frozen logistic regression with a frozen training base rate.

    All scores use the last chronological holdout, never random samples.
    Forecasts are gated by joint improvement; they are not calibrated.
    """
    base = {
        "model": "regularized_logistic_close_returns_v1",
        "target": "next_observed_session_close_strictly_higher",
        "feature_names": list(_FEATURE_NAMES),
        "input_rows": len(rows),
        "minimum_rows": _LOOKBACKS[-1] + _MIN_TRAIN + _MIN_TEST + 2,
        "forecast": None,
        "evaluation": None,
        "limitations": [
            "Daily closes only; no fundamental, volume, order-book or external data.",
            "Next observed session may be later if the instrument is suspended or history is incomplete.",
            "Scores concern direction only; they do not measure profitability or transaction costs.",
            "One chronological holdout; no statistical guarantee or probability calibration.",
        ],
    }
    try:
        days, closes = _parse(rows)
    except (ValueError, KeyError, TypeError, OverflowError):
        return {**base, "status": "invalid_data", "reason": "invalid_close_or_non_unique_date_order"}

    if days:
        base["coverage"] = {
            "first_date": days[0].isoformat(),
            "last_date": days[-1].isoformat(),
            "longest_gap_calendar_days": max(((b-a).days for a, b in zip(days, days[1:], strict=False)), default=0),
        }
    if len(closes) < base["minimum_rows"]:
        return {**base, "status": "insufficient_data", "reason": "not_enough_dated_closes"}
    logs = [math.log(close) for close in closes]
    samples = [(_features(logs, i), int(closes[i+1] > closes[i]))
               for i in range(_LOOKBACKS[-1], len(closes)-1)]
    test_size = max(_MIN_TEST, len(samples) // 5)
    split = len(samples) - test_size
    # Purge the boundary sample so the last training label strictly precedes
    # the first holdout feature time.
    train, test = samples[:split-1], samples[split:]
    train_positive = sum(y for _, y in train)
    labels = [y for _, y in test]
    test_positive = sum(labels)
    base["evaluation"] = {
        "method": "chronological_holdout_one_session_purge",
        "train_samples": len(train),
        "test_samples": len(test),
        "train_positive": train_positive,
        "test_positive": test_positive,
        "train_end_target_date": days[_LOOKBACKS[-1]+split-1].isoformat(),
        "test_start_feature_date": days[_LOOKBACKS[-1]+split].isoformat(),
        "test_end_target_date": days[-1].isoformat(),
        "comparison": "constant_training_up_rate",
    }
    if len(train) < _MIN_TRAIN or min(train_positive, len(train)-train_positive,
                                      test_positive, len(test)-test_positive) < _MIN_PER_CLASS:
        return {**base, "status": "insufficient_data", "reason": "not_enough_examples_in_both_classes"}

    prior = train_positive / len(train)
    frozen = _fit(train)
    probabilities = [frozen(x) for x, _ in test]
    model_scores = _scores(labels, probabilities)
    naive_scores = _scores(labels, [prior] * len(test))
    gain = model_scores["balanced_accuracy"] - naive_scores["balanced_accuracy"]
    skill = 1 - model_scores["brier_score"] / naive_scores["brier_score"]
    base["evaluation"].update({
        "training_up_rate": prior, "model": model_scores, "naive": naive_scores,
        "balanced_accuracy_gain": gain, "brier_skill": skill,
    })
    # Guard against one period carrying the whole result.
    halves_beat_naive = all(
        _scores(y, p)["brier_score"] < _scores(y, [prior] * len(y))["brier_score"]
        for y, p in ((labels[:test_size//2], probabilities[:test_size//2]),
                     (labels[test_size//2:], probabilities[test_size//2:]))
    )
    if gain < 0.02 or skill < 0.02 or not halves_beat_naive:
        return {**base, "status": "no_demonstrated_skill", "reason": "did_not_robustly_beat_naive"}

    # Evaluation above stays strictly out-of-sample; only the forecast is
    # refit with observations available at the current close.
    probability = _fit(samples)(_features(logs, len(closes)-1))
    return {
        **base, "status": "experimental_signal",
        "forecast": {
            "as_of": days[-1].isoformat(),
            "next_session_up_probability": probability,
            "direction": "up" if probability > 0.5 else "not_up",
            "probability_calibrated": False,
        },
    }
