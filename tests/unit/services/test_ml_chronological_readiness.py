from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pandas as pd
import pytest

from core.result import Result
from ml.daily_ohlcv import HOLDOUT_CONTRACT, quotes_to_daily_frame
from ml.evaluation.return_baselines import compare_return_baselines
from ml.types import FeatureMatrix, ModelArtifactMeta, PredictionResult
from services.inference_service import InferenceService, _PipelineAdapter
from services.training_service import TrainingService


def _frame(n=240):
    close = 100.0 + np.arange(n) % 2
    df = pd.DataFrame({
        "date": pd.date_range("2024-01-01", periods=n),
        "open": close, "high": close + 1, "low": close - 1, "close": close, "volume": 1000,
    })
    df.attrs["instrument_id"] = "verified-ID"
    return df


def _holdout(**changes):
    return {
        "contract": HOLDOUT_CONTRACT, "symbol": "X", "instrument_id": "verified-ID",
        "train_samples": 150, "holdout_samples": 40, "purged_samples": 1,
        "last_training_target_date": "2024-06-01", "first_holdout_feature_date": "2024-06-02",
        "last_holdout_target_date": "2024-07-14",
        "baseline": {"demonstrated_skill": True, "relative_mae_improvement": 0.1,
                     "beats_stronger_naive_in_both_halves": True},
        **changes,
    }


def _quote(day, instrument_id="verified-ID", close=100, timeframe="1d"):
    return SimpleNamespace(
        gregorian_date=date.fromisoformat(day), date=day, timeframe=timeframe,
        instrument_id=instrument_id, price_open=100, price_first=100,
        price_high=102, price_max=102, price_low=98, price_min=98,
        price_close=close, price_last=101, volume=10,
    )


def test_label_does_not_jump_across_an_excluded_feature_day(monkeypatch):
    service = TrainingService()
    bars = _frame(7)
    bars["close"] = bars["open"] = [100, 102, 110, 115, 120, 110, 125]
    bars["low"] = bars["close"] - 1
    bars["high"] = bars["close"] + 1

    def fake_features(df, *_):
        return df[["close"]].drop(pd.Timestamp("2024-01-03"))

    monkeypatch.setattr("services.training_service.feature_frame", fake_features)
    _, y = service._build_features(bars)
    assert y.data.at[pd.Timestamp("2024-01-02")] == pytest.approx((110 - 102) / 102)
    assert pd.Timestamp("2024-01-07") not in y.data.index


def test_holdout_purges_training_target_before_first_holdout_feature():
    service = TrainingService()
    X, y = service._build_features(_frame())
    X_train, X_val, y_train, y_val = service._split_time_series(X, y)
    assert X_train.index.equals(y_train.data.index)
    assert X_val.index.equals(y_val.data.index)
    assert X_val.index[0] - X_train.index[-1] == pd.Timedelta(days=2)
    assert len(X_val.index) >= 40
    with pytest.raises(ValueError, match="not enough valid targets"):
        service._split_time_series(*service._build_features(_frame(140)))


def test_quote_validation_rejects_mixed_instruments_and_guessing_close():
    separate = _quote("2024-01-02", instrument_id="second")
    with pytest.raises(ValueError, match="identity"):
        quotes_to_daily_frame([_quote("2024-01-01"), separate])
    with pytest.raises(ValueError, match="duplicate"):
        quotes_to_daily_frame([_quote("2024-01-01"), _quote("2024-01-01")])
    with pytest.raises(ValueError, match="bounds"):
        quotes_to_daily_frame([_quote("2024-01-01", close=0)])
    valid = quotes_to_daily_frame([_quote("2024-01-01"), _quote("2024-01-01", timeframe="15m")])
    assert len(valid) == 1
    assert valid.attrs["instrument_id"] == "verified-ID"


@pytest.mark.asyncio
async def test_training_baseline_cannot_publish_or_evict_existing_artifact(monkeypatch):
    service = TrainingService(artifact_manager=MagicMock())
    monkeypatch.setattr(service, "_fetch_ohlcv", AsyncMock(return_value=Result.ok(_frame())))
    monkeypatch.setattr(service, "_invalidate_model_cache", MagicMock())
    flat = MagicMock()
    flat.predict.side_effect = lambda X: PredictionResult(predictions=np.zeros(X.shape[0]))
    monkeypatch.setattr("services.training_service.model_registry.create", lambda x: flat)
    result = await service.train_with_db_data("X", "linear_regression")
    assert not result.success and "baselines" in result.error
    service.artifact_manager.save_model.assert_not_called()
    service._invalidate_model_cache.assert_not_called()


@pytest.mark.asyncio
async def test_training_uses_symbol_query_and_never_uses_synthetic_quotes():
    assert not (await TrainingService()._fetch_ohlcv("X", "", "")).success
    repo = MagicMock()
    repo.get_range_by_symbol = AsyncMock(return_value=Result.ok([_quote("2024-01-02")]))
    service = TrainingService(quote_repo=repo)
    result = await service._fetch_ohlcv("X", "2024-01-01", "2024-01-05")
    assert result.success
    repo.get_range_by_symbol.assert_awaited_once_with("X", date(2024, 1, 1), date(2024, 1, 5))
    repo.get_range.assert_not_called()


def test_frozen_naive_and_shape_check():
    report = compare_return_baselines([0.01] * 120, [0.02] * 40, [0.03] * 40)
    assert report["stronger_naive"] == "train_median"
    assert not report["demonstrated_skill"]
    with pytest.raises(ValueError, match="count"):
        compare_return_baselines([0.01], [0.01, 0.02], [0.01])


def test_pipeline_adapter_never_zero_fills_missing_schema():
    pipe = MagicMock()
    pipe.feature_names_in_ = ["close", "volume"]
    model = _PipelineAdapter(pipe, ["close", "volume"])
    with pytest.raises(ValueError, match="missing"):
        model.predict(FeatureMatrix(data=pd.DataFrame({"close": [100.0]})))
    pipe.predict.assert_not_called()


@pytest.mark.asyncio
async def test_manual_prediction_without_validated_model_abstains():
    service = InferenceService(artifact_manager=MagicMock())
    service.artifact_manager.load_model.side_effect = FileNotFoundError
    response = await service.predict("xgboost", {"symbol": "X", "price_close": 100})
    assert not response.success and response.value is None
    service.artifact_manager.load_model.assert_called_once_with("xgboost_X")
    assert not (await service.predict("xgboost", {"symbol": "X"})).success


@pytest.mark.asyncio
async def test_manual_prediction_reorders_input_and_claims_no_confidence():
    model = MagicMock()
    model.predict.return_value = PredictionResult(predictions=[0.001])
    meta = ModelArtifactMeta("xgboost_X", "v1", params={"holdout": _holdout()},
                             feature_names=["close", "volume"])
    service = InferenceService(artifact_manager=MagicMock())
    service.artifact_manager.load_model.return_value = (model, meta)
    result = await service.predict("xgboost", {"symbol": "X", "volume": 200, "close": 100})
    assert result.success and result.value.metadata["confidence"] is None
    assert list(model.predict.call_args.args[0].to_df().columns) == ["close", "volume"]
    bad = await service.predict("xgboost", {"symbol": "X", "close": 100})
    assert not bad.success
    assert model.predict.call_count == 1


@pytest.mark.asyncio
async def test_real_prediction_rejects_identity_conflict_and_foreign_vintage(monkeypatch):
    service = InferenceService(artifact_manager=MagicMock())
    bars = _frame(240)
    monkeypatch.setattr(service, "_fetch_latest_quotes", AsyncMock(return_value=Result.ok(bars)))
    monkeypatch.setattr("services.inference_service.latest_completed_day", lambda: bars.date.iloc[-1].date())
    model = MagicMock()
    meta = ModelArtifactMeta("xgboost_X", "v1", params={"holdout": _holdout(instrument_id="other")},
                             feature_names=["close"])
    service.artifact_manager.load_model.return_value = (model, meta)
    assert not (await service.predict_real("xgboost", "X")).success
    meta.params["holdout"] = _holdout(last_holdout_target_date="2025-01-01")
    response = await service.predict_real("xgboost", "X")
    assert not response.success and "predates" in response.error
    model.predict.assert_not_called()
