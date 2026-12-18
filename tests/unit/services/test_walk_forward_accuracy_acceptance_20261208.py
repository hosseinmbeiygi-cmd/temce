"""Regression: direction diagnostics cannot certify imaginary trades."""
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from ml.types import FeatureMatrix, TargetVector
from services.walk_forward_validator import WalkForwardValidator


def test_accuracy_is_per_row_not_mean_threshold():
    target = TargetVector(pd.Series([1.0, 0.0, 1.0, 0.0]), task_type="classification")
    predicted = SimpleNamespace(predictions=[0.9, 0.1, 0.8, 0.2], mean=0.5)
    assert WalkForwardValidator._evaluate_predictions(predicted, target) == 1.0


@pytest.mark.parametrize("values", ([0.8], [0.9, np.nan], [[0.1, 0.9], [0.8, 0.2]], None))
def test_unaligned_or_nonfinite_predictions_fail(values):
    target = TargetVector(pd.Series([0.0, 1.0]))
    with pytest.raises(ValueError):
        WalkForwardValidator._evaluate_predictions(SimpleNamespace(predictions=values), target)


@pytest.mark.asyncio
async def test_close_only_diagnostic_reports_no_financial_trade_evidence(monkeypatch):
    y = pd.Series([1.0, 0.0, 1.0, 0.0], name="direction_up")
    fm = FeatureMatrix(pd.DataFrame({"a":[1.0, 2.0, 3.0, 4.0]}))
    target = TargetVector(y, task_type="classification")
    monkeypatch.setattr(
        "services.walk_forward_validator.SignalFeaturePipeline.prepare_training_data",
        lambda *a, **k: (fm,target),
    )

    class Perfect:
        def fit(self, *a, **k):
            return None
        def predict(self, *a, **k):
            return SimpleNamespace(predictions=y.to_numpy(), mean=0.5)

    monkeypatch.setattr("services.walk_forward_validator.model_registry.create",lambda *a, **k:Perfect())
    feats = [SimpleNamespace(timestamp=i) for i in range(120)]
    result = await WalkForwardValidator().validate_model(
        "stock","fixture",feats,closes=[100.0+i for i in range(121)],num_windows=3,
    )
    assert result.success, result.error
    val = result.unwrap()
    assert val.avg_test_accuracy == 1.0
    assert val.oos_trade_count == 0
    assert val.acceptance_passed is False
    assert any("verified next-open fills" in reason for reason in val.acceptance_reasons)
