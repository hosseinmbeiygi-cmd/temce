from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.result import Result
from jobs.job_context import JobContext


@pytest.mark.asyncio
async def test_model_training_job_uses_training_service_contract(monkeypatch) -> None:
    from jobs.definitions.ml_jobs import ModelTrainingJob

    train = AsyncMock(return_value=Result.ok("run-1"))
    model = SimpleNamespace(name="model-1")
    monkeypatch.setattr("services.training_service.TrainingService.train", train)
    monkeypatch.setattr("jobs.definitions.ml_jobs.ModelTrainingJob._invalidate_after_retrain", lambda *_: None)

    result = await ModelTrainingJob().execute(
        JobContext(
            job_id="job-1",
            job_name="ModelTrainingJob",
            params={
                "model": model,
                "dataset_config": {"split": "time"},
                "params": {"seed": 42},
            },
        )
    )

    assert result.success is True
    train.assert_awaited_once_with(model=model, dataset_config={"split": "time"}, seed=42)


@pytest.mark.asyncio
async def test_batch_inference_job_passes_feature_payload_to_predict(monkeypatch) -> None:
    from jobs.definitions.ml_jobs import BatchInferenceJob

    predict = AsyncMock(return_value=Result.ok(SimpleNamespace()))
    monkeypatch.setattr("services.inference_service.InferenceService.predict", predict)

    result = await BatchInferenceJob().execute(
        JobContext(
            job_id="job-2",
            job_name="BatchInferenceJob",
            params={
                "model_id": "model-1",
                "features_list": [{"symbol": "فولاد", "price_close": 100.0}],
            },
        )
    )

    assert result.success is True
    assert result.data == {"predicted": 1}
    predict.assert_awaited_once_with(
        model_id="model-1",
        features={"symbol": "فولاد", "price_close": 100.0},
    )


@pytest.mark.asyncio
async def test_model_evaluation_job_uses_persisted_run_metrics(monkeypatch) -> None:
    from jobs.definitions.ml_jobs import ModelEvaluationJob

    get_metrics = AsyncMock(return_value=Result.ok({"rmse": 0.12}))
    monkeypatch.setattr("services.training_service.TrainingService.get_metrics", get_metrics)

    result = await ModelEvaluationJob().execute(
        JobContext(
            job_id="job-3",
            job_name="ModelEvaluationJob",
            params={"training_run_id": "run-1"},
        )
    )

    assert result.success is True
    assert result.data == {"metrics": {"rmse": 0.12}}
    get_metrics.assert_awaited_once_with("run-1")


@pytest.mark.asyncio
async def test_model_evaluation_job_fails_closed_without_run_id() -> None:
    from jobs.definitions.ml_jobs import ModelEvaluationJob

    result = await ModelEvaluationJob().execute(
        JobContext(job_id="job-4", job_name="ModelEvaluationJob", params={})
    )

    assert result.success is False
    assert "training_run_id" in result.error
