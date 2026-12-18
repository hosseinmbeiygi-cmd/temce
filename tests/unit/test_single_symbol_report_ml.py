from datetime import date, timedelta
from decimal import Decimal

import pytest

from services import single_symbol_report_ml as ml


def _rows(closes):
    return [{"date": date(2024, 1, 1) + timedelta(days=i), "close": close}
            for i, close in enumerate(closes)]


def test_rejects_bad_row_instead_of_joining_across_it():
    rows = _rows([100.0] * 200)
    rows[50]["close"] = float("nan")
    assert ml.run_baseline_ml(rows)["status"] == "invalid_data"
    rows[50]["close"] = 100.0
    rows[50]["date"] = rows[49]["date"]
    assert ml.run_baseline_ml(rows)["status"] == "invalid_data"


def test_abstains_on_short_or_one_class_data():
    assert ml.run_baseline_ml(_rows([100.0] * 181))["status"] == "insufficient_data"
    report = ml.run_baseline_ml(_rows([Decimal(100 + i) for i in range(220)]))
    assert report["reason"] == "not_enough_examples_in_both_classes"
    assert report["forecast"] is None


def test_abstains_on_predictor_equal_to_naive(monkeypatch):
    def fit(samples):
        prior = sum(y for _, y in samples) / len(samples)
        return lambda _: prior

    monkeypatch.setattr(ml, "_fit", fit)
    report = ml.run_baseline_ml(_rows([100.0 + i % 2 for i in range(220)]))
    assert report["status"] == "no_demonstrated_skill"
    assert report["forecast"] is None
    assert report["evaluation"]["brier_skill"] == pytest.approx(0.0)


def test_holdout_cannot_change_training_or_scaling(monkeypatch):
    actual_fit = ml._fit
    captured = []
    def fit(samples):
        captured.append(samples)
        return actual_fit(samples)
    monkeypatch.setattr(ml, "_fit", fit)
    rows = _rows([100.0 + i % 2 for i in range(220)])
    initial = ml.run_baseline_ml(rows)
    first_fit = captured[0]
    captured.clear()
    for i, row in enumerate(rows[-30:]):
        row["close"] = 120.0 + (i % 3) * 10
    other = ml.run_baseline_ml(rows)
    assert captured[0] == first_fit
    for report in (initial, other):
        ev = report["evaluation"]
        assert ev["train_end_target_date"] < ev["test_start_feature_date"]


def test_signal_requires_real_out_of_sample_improvement():
    # Contrived alternating closes are intentionally learnable; this is
    # not a claim about financial-market predictability.
    rows = _rows([100.0 + i % 2 for i in range(220)])
    report = ml.run_baseline_ml(rows)
    assert report["status"] == "experimental_signal"
    assert report["forecast"]["probability_calibrated"] is False
    assert report["forecast"]["as_of"] == rows[-1]["date"].isoformat()
    assert report["evaluation"]["model"]["balanced_accuracy"] > 0.95
    assert report["evaluation"]["brier_skill"] > 0.02
