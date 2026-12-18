"""Training service that connects real market data to the ML pipeline.

Previously: mock data + in-memory runs.
Now: fetches actual OHLCV from DB → builds technical features → trains real
sklearn/xgboost models → saves artifacts → returns real metrics.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime
from typing import Any

import numpy as np
import pandas as pd

# Ensure model classes are registered before use
import ml.models.shallow.linear_models  # noqa: F401 — registers linear_regression, logistic_regression
import ml.models.shallow.tree_models  # noqa: F401 — registers random_forest, xgboost
from core.logging import get_logger
from core.result import Result
from ml.artifacts import ArtifactManager
from ml.daily_ohlcv import (
    HOLDOUT_CONTRACT,
    HORIZON,
    MIN_HOLDOUT_SAMPLES,
    MIN_TRAIN_SAMPLES,
    checked_daily_frame,
    feature_frame,
    latest_completed_day,
    quotes_to_daily_frame,
)
from ml.evaluation.metrics import MetricsCalculator
from ml.evaluation.return_baselines import compare_return_baselines
from ml.features.price_features import PriceFeatures
from ml.features.technical_features import TechnicalFeatures
from ml.models.registry import model_registry
from ml.types import FeatureMatrix, ModelArtifactMeta, TargetVector
from repositories.quote_repository import QuoteRepository

logger = get_logger(__name__)


class TrainingService:
    """Train ML models on real market data from the database."""

    def __init__(
        self,
        quote_repo: QuoteRepository | None = None,
        artifact_manager: ArtifactManager | None = None,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> None:
        self.quote_repo = quote_repo
        self.owner_id = owner_id
        self.tenant_id = tenant_id
        self.artifact_manager = artifact_manager or ArtifactManager(
            owner_id=owner_id,
            tenant_id=tenant_id,
        )
        self.price_features = PriceFeatures(window_sizes=[5, 10, 20])
        self.technical_features = TechnicalFeatures()
        self.metrics_calc = MetricsCalculator()
        # MLD-16: in-process dict — not shared across replicas, lost on restart.
        # Run data should be persisted to Redis or the DB for a multi-replica
        # deployment.  Until then, callers must not rely on cross-process run
        # visibility or run history surviving a process restart.
        self._runs: dict[str, dict[str, Any]] = {}

    async def _fetch_ohlcv(self, symbol: str, start_date: str, end_date: str) -> Result[pd.DataFrame]:
        """Get real daily bars for a symbol; never manufacture training data."""
        if self.quote_repo is None:
            return Result.fail("No quote repository available for real-data training")
        from datetime import date

        try:
            sd = date.fromisoformat(start_date) if start_date else date(2024, 1, 1)
            ed = min(date.fromisoformat(end_date), latest_completed_day()) if end_date else latest_completed_day()
            if ed < sd:
                return Result.fail("Training end date precedes start date")
        except ValueError:
            return Result.fail("Invalid training date (expected Gregorian YYYY-MM-DD)")

        try:
            # get_range accepts instrument IDs, not user-facing symbol names.
            result = await self.quote_repo.get_range_by_symbol(symbol, sd, ed)
            if not result.success or not result.value:
                return Result.fail(f"No real daily OHLCV data for {symbol}")
            df = quotes_to_daily_frame(result.value)
            if df.index[-1].date() > ed or df.index[0].date() < sd:
                return Result.fail("Quote dates fall outside the requested training period")
            return Result.ok(df)
        except (ValueError, KeyError, TypeError) as exc:
            return Result.fail(f"Invalid daily data for {symbol}: {exc}")
        except Exception:
            logger.exception("Quote query failed for %s", symbol)
            return Result.fail(f"Quote query failed for {symbol}")

    def _prepare_target(self, df: pd.DataFrame, horizon: int = 1) -> pd.Series:
        """Create a regression target: future price change percentage."""
        future_close = df["close"].shift(-horizon)
        target = (future_close - df["close"]) / df["close"]
        return target

    def _build_features(self, df: pd.DataFrame) -> tuple[FeatureMatrix, TargetVector]:
        """Align returns to the original session axis before feature filtering."""
        bars = checked_daily_frame(df)
        target = self._prepare_target(bars, horizon=HORIZON)
        features = feature_frame(bars, self.price_features, self.technical_features)
        target = target.reindex(features.index)
        valid = target.notna() & np.isfinite(target)
        features, target = features.loc[valid], target.loc[valid]
        return (
            FeatureMatrix(data=features, feature_names=list(features.columns)),
            TargetVector(data=target, name="next_return", task_type="regression"),
        )

    def _split_time_series(self, X: FeatureMatrix, y: TargetVector, train_ratio: float = 0.8):
        """One strictly forward holdout with the label horizon purged."""
        if (
            not isinstance(X.index, pd.DatetimeIndex)
            or not X.index.is_monotonic_increasing
            or not X.index.is_unique
            or not isinstance(y.data, pd.Series)
            or not X.index.equals(y.data.index)
        ):
            raise ValueError("features and labels need the same unique chronological dates")
        if not 0 < train_ratio < 1:
            raise ValueError("train_ratio must be between zero and one")
        n = X.shape[0]
        holdout_size = max(MIN_HOLDOUT_SAMPLES, n - int(n * train_ratio))
        holdout_start = n - holdout_size
        train_stop = holdout_start - HORIZON
        if train_stop < MIN_TRAIN_SAMPLES:
            raise ValueError(
                f"not enough valid targets: need {MIN_TRAIN_SAMPLES} train, "
                f"{MIN_HOLDOUT_SAMPLES} holdout and {HORIZON} purged samples"
            )

        def subset(sl):
            return (
                FeatureMatrix(data=X.data.iloc[sl], feature_names=X.feature_names),
                TargetVector(data=y.data.iloc[sl], name=y.name, task_type=y.task_type),
            )

        X_train, y_train = subset(slice(0, train_stop))
        X_val, y_val = subset(slice(holdout_start, None))
        return X_train, X_val, y_train, y_val

    async def train_with_db_data(
        self,
        symbol: str,
        model_type: str = "xgboost",
        start_date: str = "",
        end_date: str = "",
        experiment_name: str = "",
    ) -> Result[dict[str, Any]]:
        """Fetch real data → build features → train model → save → return metrics."""
        # 1. Fetch data
        data_result = await self._fetch_ohlcv(symbol, start_date, end_date)
        if not data_result.success:
            return Result.fail(f"Data fetch failed: {data_result.error}")
        df = data_result.value
        if df is None:
            return Result.fail(f"Data fetch returned no data for {symbol}")
        instrument_id = df.attrs.get("instrument_id")
        if not instrument_id:
            return Result.fail("Cannot train without a validated instrument identity")

        try:
            bars = checked_daily_frame(df)
            X, y = self._build_features(bars)
            X_train, X_val, y_train, y_val = self._split_time_series(X, y)
            target_dates = bars["date"].shift(-HORIZON)
            train_last_target = target_dates.at[X_train.index[-1]]
            holdout_start = X_val.index[0]
            holdout_last_target = target_dates.at[X_val.index[-1]]
            if not train_last_target < holdout_start < holdout_last_target:
                return Result.fail("Training and holdout target dates overlap or are ambiguous")
        except (ValueError, TypeError, KeyError, IndexError) as exc:
            return Result.fail(f"Daily training data rejected: {exc}")

        if model_type not in {"linear_regression", "random_forest", "xgboost"}:
            return Result.fail("This return contract requires linear_regression, random_forest or xgboost")

        # 4. Create model
        try:
            model = model_registry.create(model_type)
        except ValueError:
            available = model_registry.list_models()
            return Result.fail(f"Unknown model '{model_type}'. Available: {', '.join(available)}")

        # 5. Train
        try:
            logger.info("Training %s on %s — %d train / %d val samples", model_type, symbol, X_train.shape[0], X_val.shape[0])
            model.fit(X_train, y_train)

            preds = model.predict(X_val)
            baseline = compare_return_baselines(y_train.values, y_val.values, preds.predictions)
            if not baseline["demonstrated_skill"]:
                return Result.fail(
                    "Model did not beat the stronger of zero-return and train-median "
                    f"baselines in both chronological holdout halves (model MAE "
                    f"{baseline['model_mae']:.6g}, zero MAE {baseline['zero_return_mae']:.6g}, "
                    f"median MAE {baseline['train_median_mae']:.6g}); no artifact saved"
                )
            metrics = self.metrics_calc.compute(y_val.values, preds.predictions, task="regression")
            # Percentage error is ill-defined for near-zero or zero returns.
            metrics.pop("mape", None)
            if not all(np.isfinite(value) for value in metrics.values()):
                return Result.fail("Held-out metrics were non-finite; no artifact saved")
        except Exception as e:
            logger.exception("Training failed for %s/%s", symbol, model_type)
            return Result.fail(f"Training error: {e}")

        def iso(day):
            return day.date().isoformat()

        evaluation = {
            "contract": HOLDOUT_CONTRACT,
            "symbol": symbol,
            "instrument_id": instrument_id,
            "target": "return_to_next_observed_close",
            "feature_as_of": "completed_daily_close",
            "train_samples": X_train.shape[0],
            "holdout_samples": X_val.shape[0],
            "purged_samples": HORIZON,
            "last_training_target_date": iso(train_last_target),
            "first_holdout_feature_date": iso(holdout_start),
            "last_holdout_target_date": iso(holdout_last_target),
            "baseline": baseline,
        }
        run_id = uuid.uuid4().hex[:12]
        meta = ModelArtifactMeta(
            model_id=f"{model_type}_{symbol}",
            version=f"v1-{run_id[:8]}",
            metrics=metrics,
            params={**model.params, "holdout": evaluation},
            feature_names=X.feature_names,
            stage="development",
            dataset_hash=hashlib.sha256(
                pd.util.hash_pandas_object(bars, index=True).to_numpy().tobytes()
            ).hexdigest(),
        )
        try:
            artifact_path = self.artifact_manager.save_model(model, meta)
        except Exception:
            logger.exception("Could not save model artifact for %s/%s", symbol, model_type)
            return Result.fail("Model trained but artifact save failed; no completion was recorded")

        if self.owner_id is None:
            self._invalidate_model_cache(symbol, model_type)
        else:
            self._invalidate_model_cache(symbol, model_type, self.owner_id, self.tenant_id)

        run = {
            "id": run_id,
            "experiment_name": experiment_name or f"{model_type}-{symbol}-{datetime.now(UTC).strftime('%Y%m%d')}",
            "model_type": model_type,
            "symbol": symbol,
            "symbols": [symbol],
            "status": "completed",
            "metrics": metrics,
            "evaluation": evaluation,
            "feature_names": X.feature_names,
            "artifact_path": artifact_path,
            "artifact_save_error": None,
            "train_samples": X_train.shape[0],
            "val_samples": X_val.shape[0],
            "start_date": start_date,
            "end_date": end_date,
            "created_at": datetime.now(UTC).isoformat(),
        }
        self._runs[run_id] = run

        return Result.ok(run)

    @staticmethod
    def _invalidate_model_cache(
        symbol: str,
        algorithm: str,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> None:
        """Evict the freshly-retrained model from the ModelLoader LRU cache.

        Called after every successful retrain so the next
        ``get_model(symbol, algorithm)`` call loads the new artifact from disk
        instead of returning the stale in-memory copy.  Failure to invalidate
        is non-fatal — it only means one more stale read until the next call.
        """
        try:
            from ml.model_loader import get_model_loader

            get_model_loader(owner_id=owner_id, tenant_id=tenant_id).invalidate(
                symbol=symbol,
                algorithm=algorithm,
            )
            logger.info("ModelLoader cache invalidated for %s/%s (auto-refresh)", symbol, algorithm)
        except Exception as e:  # pragma: no cover - defensive
            logger.warning("Could not invalidate ModelLoader cache for %s/%s: %s", symbol, algorithm, e)

    async def train(self, model, dataset_config, **kwargs):
        """Original method: delegate to real Trainer (kept for compatibility)."""
        from ml.training.trainer import Trainer
        trainer = Trainer()
        return await trainer.train(model, dataset_config, **kwargs)

    async def start_training(
        self, experiment_name: str = "", model_type: str = "xgboost", symbols: list[str] | None = None
    ) -> Result[dict[str, Any]]:
        run_id = uuid.uuid4().hex[:12]
        run = {
            "id": run_id,
            "experiment_name": experiment_name,
            "model_type": model_type,
            "symbols": symbols or [],
            "status": "running",
            "metrics": {},
        }
        self._runs[run_id] = run
        return Result.ok(run)

    async def get_training_status(self, run_id: str) -> Result[dict[str, Any] | None]:
        return Result.ok(self._runs.get(run_id))

    async def list_runs(self) -> Result[list[dict[str, Any]]]:
        return Result.ok(list(self._runs.values()))

    async def cancel_run(self, run_id: str) -> Result[bool]:
        if run_id in self._runs:
            self._runs[run_id]["status"] = "cancelled"
            return Result.ok(True)
        return Result.fail("Run not found")

    async def get_metrics(self, run_id: str) -> Result[dict[str, Any]]:
        run = self._runs.get(run_id)
        if run:
            return Result.ok(run.get("metrics", {}))
        return Result.fail("Run not found")

    async def get_feature_importance(self, run_id: str) -> Result[dict[str, float]]:
        """Get feature importance for a completed training run."""
        run = self._runs.get(run_id)
        if not run:
            return Result.fail("Run not found")
        if run.get("status") != "completed":
            return Result.fail("Run not yet completed")

        artifact_path = run.get("artifact_path", "")
        if not artifact_path:
            return Result.fail("No artifact saved (run was simulated)")

        sym = run.get('symbol', '') or (run.get('symbols') or [''])[0]
        try:
            model, _ = self.artifact_manager.load_model(
                f"{run['model_type']}_{sym}",
                version="latest",
            )
        except Exception:
            return Result.fail("Could not load model artifact")

        importance = {}
        if hasattr(model, "feature_importances_"):
            feature_names = run.get("feature_names", [])
            importances = model.feature_importances_
            for i, name in enumerate(feature_names):
                if i < len(importances):
                    importance[name] = float(importances[i])
            # Sort by importance descending
            importance = dict(sorted(importance.items(), key=lambda x: -x[1]))
        elif hasattr(model, "coef_"):
            feature_names = run.get("feature_names", [])
            coefs = abs(model.coef_)
            if coefs.ndim > 1:
                coefs = coefs[0]
            for i, name in enumerate(feature_names):
                if i < len(coefs):
                    importance[name] = float(coefs[i])
            importance = dict(sorted(importance.items(), key=lambda x: -x[1]))

        return Result.ok(importance)
