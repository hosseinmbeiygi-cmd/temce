"""Inference service that uses real trained models for predictions.

No mock data. When no trained model is available, returns a clear error
instead of fabricated predictions.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, date, datetime, timedelta
from numbers import Real
from typing import Any

import numpy as np
import pandas as pd

# Ensure model classes are registered before use
import ml.models.shallow.linear_models  # noqa: F401
import ml.models.shallow.tree_models  # noqa: F401
from core.logging import get_logger
from core.result import Result
from ml.artifacts import ArtifactManager
from ml.daily_ohlcv import (
    checked_daily_frame,
    feature_frame,
    latest_completed_day,
    quotes_to_daily_frame,
    verified_holdout,
)
from ml.features.price_features import PriceFeatures
from ml.features.technical_features import TechnicalFeatures
from ml.models.base import BaseModel
from ml.types import FeatureMatrix, PredictionResult
from repositories.quote_repository import QuoteRepository

logger = get_logger(__name__)


def _align_features(fm: FeatureMatrix, names: list[str]) -> FeatureMatrix:
    if not names or len(set(names)) != len(names):
        raise ValueError("model has no unique feature schema")
    frame = fm.to_df()
    if not frame.columns.is_unique or not set(names).issubset(frame.columns):
        raise ValueError("model inputs missing or ambiguous; cannot invent features")
    aligned = frame.loc[:, names].apply(pd.to_numeric, errors="coerce")
    if aligned.empty or not np.isfinite(aligned.to_numpy(dtype=float)).all():
        raise ValueError("model inputs contain missing or non-finite values")
    return FeatureMatrix(data=aligned, feature_names=list(names))


def _predict_return(model, fm: FeatureMatrix) -> float:
    prediction = np.asarray(model.predict(fm).predictions, dtype=float).reshape(-1)
    if prediction.size != 1 or not np.isfinite(prediction[0]) or prediction[0] <= -1:
        raise ValueError("model did not produce one valid finite return")
    return float(prediction[0])


class _PipelineAdapter:
    """Adapt a trained sklearn Pipeline without zero-filling unknown features."""

    def __init__(self, pipeline: Any, feature_names: list[str]) -> None:
        self._pipeline = pipeline
        self._feature_names = list(feature_names)

    @property
    def _final_estimator(self) -> Any:
        steps = getattr(self._pipeline, "steps", None)
        if steps:
            return steps[-1][1]
        return self._pipeline

    @property
    def _model(self) -> Any:
        return self._final_estimator

    @property
    def feature_importances_(self) -> Any:
        return getattr(self._final_estimator, "feature_importances_", None)

    @property
    def coef_(self) -> Any:
        return getattr(self._final_estimator, "coef_", None)

    def predict(self, fm: FeatureMatrix):
        from types import SimpleNamespace

        expected = getattr(self._pipeline, "feature_names_in_", None)
        columns = list(expected) if expected is not None else self._feature_names
        if columns != self._feature_names:
            raise ValueError("saved feature schema disagrees with fitted pipeline")
        aligned = _align_features(fm, columns)
        return SimpleNamespace(predictions=np.asarray(self._pipeline.predict(aligned.to_df())))


class InferenceService:
    """Real ML inference backed by trained models and live market data."""

    def __init__(
        self,
        quote_repo: QuoteRepository | None = None,
        artifact_manager: ArtifactManager | None = None,
        model_repo=None,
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
        self.model_repo = model_repo  # MlRepository (optional) — DB-registered models
        self.price_features = PriceFeatures(window_sizes=[5, 10, 20])
        self.technical_features = TechnicalFeatures()
        self._model_cache: dict[str, Any] = {}

    async def _fetch_latest_quotes(self, symbol: str, limit: int = 180) -> Result[pd.DataFrame]:
        """Obtain only completed daily bars and a unique stable identity."""
        if self.quote_repo is None:
            return Result.fail("No quote repository available for real-data inference")
        end = latest_completed_day()
        start = end - timedelta(days=limit)
        try:
            result = await self.quote_repo.get_range_by_symbol(symbol, start, end)
            if not result.success or not result.value:
                return Result.fail(f"No daily quote data for {symbol}")
            df = quotes_to_daily_frame(result.value)
            if df.index[-1].date() > end or df.index[0].date() < start:
                return Result.fail("Quotes returned outside the completed date window")
            return Result.ok(df)
        except (ValueError, KeyError, TypeError) as exc:
            return Result.fail(f"Invalid daily data for {symbol}: {exc}")
        except Exception:
            logger.exception("Quote query failed for %s", symbol)
            return Result.fail(f"Quote query failed for {symbol}")

    def _build_prediction_features(self, df: pd.DataFrame) -> FeatureMatrix:
        bars = checked_daily_frame(df)
        features = feature_frame(bars, self.price_features, self.technical_features)
        latest = features.loc[features.index == bars.index[-1]]
        return FeatureMatrix(data=latest, feature_names=list(features.columns))

    def _extract_feature_importance(self, model: Any, feature_names: list[str]) -> dict[str, float]:
        estimator = getattr(model, "_model", model)
        weights = getattr(estimator, "feature_importances_", None)
        if weights is None:
            weights = getattr(estimator, "coef_", None)
            if weights is not None:
                weights = np.abs(weights)
        if weights is None:
            return {}
        weights = np.asarray(weights)
        if weights.ndim != 1 or weights.size != len(feature_names):
            return {}
        importance = {name: float(weight) for name, weight in zip(feature_names, weights, strict=False)
                      if np.isfinite(weight)}
        return dict(sorted(importance.items(), key=lambda item: -item[1])[:15])

    @staticmethod
    def _candidate_ids(model_id: str, symbol: str) -> list[str]:
        suffix = "_" + symbol
        if not symbol.strip() or symbol != symbol.strip():
            raise ValueError("a specific symbol is required for validated inference")
        return [model_id if model_id.endswith(suffix) else model_id + suffix]

    async def _load_validated_model(
        self, model_id: str, symbol: str, fm: FeatureMatrix, *, instrument_id: str | None = None,
    ):
        for candidate in self._candidate_ids(model_id, symbol):
            if self.model_repo is not None:
                loaded = await self._load_from_db_registry(
                    candidate, fm, verified_symbol=symbol, instrument_id=instrument_id,
                )
                if loaded is not None:
                    model, names, _, evaluation = loaded
                    return model, names, evaluation
            try:
                model, meta = await asyncio.to_thread(self.artifact_manager.load_model, candidate)
                if meta.model_id != candidate:
                    raise ValueError("artifact model ID does not match request")
                evaluation = verified_holdout(meta.params, symbol, instrument_id=instrument_id)
                return model, meta.feature_names, evaluation
            except Exception:
                logger.debug("Validated artifact %s not available", candidate, exc_info=True)
        raise ValueError(f"No validated trained model for {model_id}/{symbol}")

    async def predict_real(self, model_id: str, symbol: str) -> Result[dict[str, Any]]:
        """Predict from a validated, matching artifact, or abstain."""
        df_result = await self._fetch_latest_quotes(symbol)
        df = df_result.value
        if not df_result.success or df is None or df.empty:
            return Result.fail(df_result.error or f"No data for {symbol}")
        try:
            instrument_id = df.attrs.get("instrument_id")
            if not instrument_id:
                raise ValueError("Cannot predict without a validated instrument identity")
            bars = checked_daily_frame(df)
            as_of = bars.index[-1].date()
            age = (latest_completed_day() - as_of).days
            if age < 0 or age > 10:
                raise ValueError("latest completed quote is stale or future-dated")
            fm = self._build_prediction_features(bars)
            if fm.shape[0] == 0:
                raise ValueError("no valid features for the latest completed daily bar")
            model, feature_names, evaluation = await self._load_validated_model(
                model_id, symbol, fm, instrument_id=instrument_id,
            )
            if as_of < date.fromisoformat(evaluation["last_holdout_target_date"]):
                raise ValueError("quote predates the model's holdout evaluation")
            prediction_val = _predict_return(model, _align_features(fm, feature_names))
            last_close = float(bars["close"].iloc[-1])
            price = last_close * (1 + prediction_val)
            if not np.isfinite(price) or not np.isfinite(prediction_val * 100):
                raise ValueError("model output is outside a finite price range")
            return Result.ok({
                "symbol": symbol,
                "model_id": model_id,
                "prediction": round(price, 2),
                "predicted_change_pct": round(prediction_val * 100, 2),
                "last_price": last_close,
                "confidence": None,
                "forecast_status": "experimental",
                "feature_importance": self._extract_feature_importance(model, feature_names),
                "model_loaded_from": "artifact",
                "evaluation": evaluation,
                "as_of": as_of.isoformat(),
                "samples": len(bars),
                "timestamp": datetime.now(UTC).isoformat(),
            })
        except (ValueError, KeyError, TypeError) as exc:
            return Result.fail(str(exc))
        except Exception:
            logger.exception("Inference failed for %s/%s", model_id, symbol)
            return Result.fail(f"Inference failed for {model_id}/{symbol}")

    async def _load_from_db_registry(
        self, model_id: str, fm: FeatureMatrix, *,
        verified_symbol: str | None = None, instrument_id: str | None = None,
    ):
        """Load a model pipeline registered in ml_model_versions (DB).

        Returns (model, feature_names, from_path) or None when not found.
        Handles both ``model_pipeline.pkl`` (new format) and ``model.pkl``, and
        both container formats the artifacts use — bare pickle and the
        zlib-wrapped joblib dump the training toolchain writes (audit F-01).
        """
        import json as json_lib
        from pathlib import Path

        from ml.artifacts import load_artifact_file

        try:
            from core.database import and_, or_, select
            from models.ml import MlModelVersionModel

            session = getattr(self.model_repo, "_session", None)
            if session is None:
                return None
            # Prefer the production version (set from latest_path.txt by the
            # registration script); fall back to most recently created.
            stmt = select(MlModelVersionModel).where(MlModelVersionModel.model_id == model_id)
            if self.owner_id is not None:
                private_scope = MlModelVersionModel.user_id == self.owner_id
                if self.tenant_id is not None:
                    private_scope = and_(
                        private_scope,
                        MlModelVersionModel.tenant_id == self.tenant_id,
                    )
                stmt = stmt.where(or_(MlModelVersionModel.user_id.is_(None), private_scope))
            stmt = stmt.order_by(MlModelVersionModel.created_at.desc())
            rows = (await session.execute(stmt)).scalars().all()
            row = next((r for r in rows if r.stage == "production"), rows[0] if rows else None)
            if row is None or not row.artifact_path:
                return None
            if verified_symbol is not None and row.stage != "production":
                return None
            params = {}
            if row.parameters:
                with contextlib.suppress(json_lib.JSONDecodeError, TypeError):
                    raw = row.parameters
                    parsed = raw if isinstance(raw, dict) else json_lib.loads(raw)
                    if isinstance(parsed, dict):
                        params = parsed
            evaluation = None
            if verified_symbol is not None:
                evaluation = verified_holdout(params, verified_symbol, instrument_id=instrument_id)
                if not params.get("feature_names"):
                    return None

            artifact_dir = Path(row.artifact_path)
            if not self.artifact_manager.is_allowed_artifact_path(artifact_dir):
                logger.warning("Refusing ML artifact outside the current owner namespace: %s", artifact_dir)
                return None
            pipeline_file = artifact_dir / "model_pipeline.pkl"
            if not pipeline_file.exists():
                pipeline_file = artifact_dir / "model.pkl"
            if not pipeline_file.exists():
                return None

            def _read_pickle() -> Any:
                return load_artifact_file(pipeline_file)

            loaded = await asyncio.to_thread(_read_pickle)

            trained_features = list(fm.feature_names)
            stored = params.get("feature_names")
            if isinstance(stored, list) and stored:
                trained_features = [str(name) for name in stored]

            model = loaded if isinstance(loaded, BaseModel) else _PipelineAdapter(loaded, trained_features)
            if evaluation is not None:
                return model, trained_features, True, evaluation
            return model, trained_features, True
        except Exception as e:
            logger.debug("DB registry load failed for %s: %s", model_id, e)
            return None

    async def predict(self, model_id: str, features: dict[str, Any]) -> Result[PredictionResult]:
        """Score caller-provided features with a matching, evaluated model only."""
        try:
            symbol = features.get("symbol")
            if not isinstance(symbol, str):
                raise ValueError("features must specify the validated model's symbol")
            numeric = {k: float(v) for k, v in features.items()
                       if isinstance(v, Real) and not isinstance(v, bool)}
            if not numeric:
                raise ValueError("No numeric model features were provided")
            fm = FeatureMatrix(data=pd.DataFrame([numeric]), feature_names=list(numeric))
            model, names, evaluation = await self._load_validated_model(model_id, symbol, fm)
            pred = _predict_return(model, _align_features(fm, names))
            return Result.ok(PredictionResult(
                predictions=np.array([pred]), model_id=model_id,
                metadata={
                    "confidence": None,
                    "source": "artifact",
                    "forecast_status": "experimental_caller_supplied_features",
                    "evaluation": evaluation,
                },
            ))
        except (ValueError, KeyError, TypeError) as exc:
            return Result.fail(str(exc))
        except Exception:
            logger.exception("Caller-supplied feature inference failed for %s", model_id)
            return Result.fail(f"Inference failed for {model_id}")

    async def batch_predict(self, model_id: str, features_list: list[dict[str, Any]]) -> Result[list[PredictionResult]]:
        results: list[PredictionResult] = []
        for ft in features_list:
            r = await self.predict(model_id, ft)
            if r.success and r.value:
                results.append(r.value)
        return Result.ok(results)

    async def train(self, model_id: str, symbol: str, start_date: str, end_date: str) -> Result[dict[str, Any]]:
        """Train a model on real data (delegates to TrainingService)."""
        from services.training_service import TrainingService

        trainer = TrainingService(
            quote_repo=self.quote_repo,
            artifact_manager=self.artifact_manager,
            owner_id=self.owner_id,
        )
        return await trainer.train_with_db_data(symbol, model_id, start_date, end_date)

    async def get_comparison(self) -> Result[list[dict[str, Any]]]:
        """Compare all trained models across all symbols.

        Sources (in priority order):
        1. DB ml_models + ml_model_versions (real trained models)
        2. Global training service completed runs
        3. Artifact manager files
        """
        import json as json_lib

        comparisons = []
        seen: set[str] = set()

        # 1. DB-registered models (real trained artifacts)
        try:
            if self.model_repo is not None:
                session = getattr(self.model_repo, "_session", None)
                if session is not None:
                    from core.database import and_, or_, select
                    from models.ml import MlModelModel, MlModelVersionModel

                    model_stmt = select(MlModelModel)
                    version_stmt = select(MlModelVersionModel).order_by(
                        MlModelVersionModel.created_at.desc()
                    )
                    if self.owner_id is not None:
                        # Public/system rows are readable; private rows must
                        # belong to the authenticated owner.  The previous
                        # unscoped comparison query could expose another
                        # tenant's model metadata through this read-only view.
                        model_scope = or_(
                            MlModelModel.user_id.is_(None),
                            MlModelModel.user_id == self.owner_id,
                        )
                        version_scope = or_(
                            MlModelVersionModel.user_id.is_(None),
                            MlModelVersionModel.user_id == self.owner_id,
                        )
                        if self.tenant_id is not None:
                            model_scope = or_(
                                MlModelModel.user_id.is_(None),
                                and_(
                                    MlModelModel.user_id == self.owner_id,
                                    MlModelModel.tenant_id == self.tenant_id,
                                ),
                            )
                            version_scope = or_(
                                MlModelVersionModel.user_id.is_(None),
                                and_(
                                    MlModelVersionModel.user_id == self.owner_id,
                                    MlModelVersionModel.tenant_id == self.tenant_id,
                                ),
                            )
                        model_stmt = model_stmt.where(model_scope)
                        version_stmt = version_stmt.where(version_scope)

                    models = (await session.execute(model_stmt)).scalars().all()
                    versions = (
                        await session.execute(version_stmt)
                    ).scalars().all()
                    ver_by_model: dict[str, list] = {}
                    for v in versions:
                        ver_by_model.setdefault(v.model_id, []).append(v)

                    for m in models:
                        m_versions = ver_by_model.get(m.id, [])
                        if not m_versions:
                            continue
                        latest = next(
                            (v for v in m_versions if v.stage == "production"),
                            m_versions[0],
                        )
                        metrics = {}
                        if latest.metrics:
                            try:
                                metrics = json_lib.loads(latest.metrics)
                            except (json_lib.JSONDecodeError, TypeError):
                                metrics = {}
                        parts = m.name.split("_", 1)
                        key = m.id
                        if key not in seen:
                            seen.add(key)
                            comparisons.append({
                                "model_type": parts[0] if len(parts) > 1 else (m.framework or ""),
                                "symbol": parts[1] if len(parts) > 1 else "",
                                "metrics": metrics,
                                "version": latest.version,
                                "run_id": latest.training_run_id or "",
                                "artifact_path": latest.artifact_path or "",
                                "source": "db",
                            })
        except Exception as e:
            logger.warning("DB comparison failed: %s", e)

        # 2. Check global training service for completed runs
        from services.global_training_service import get_training_service

        # Keep in-process training runs isolated as well as persisted rows.
        # Passing no owner here would expose the process-wide demo/legacy run
        # store to every authenticated comparison request.
        ts = get_training_service(self.owner_id)
        runs_result = await ts.list_runs()
        if runs_result.success and runs_result.value is not None:
            for run in runs_result.value:
                if run.get("status") == "completed" and run.get("metrics"):
                    # Support both 'symbol' (real) and 'symbols' (demo) keys
                    sym = run.get("symbol", "")
                    if not sym:
                        sym_list = run.get("symbols", [])
                        sym = sym_list[0] if sym_list else ""
                    key = f"{run['model_type']}_{sym}"
                    if key not in seen:
                        seen.add(key)
                        comparisons.append({
                            "model_type": run["model_type"],
                            "symbol": sym,
                            "metrics": run["metrics"],
                            "run_id": run.get("id", ""),
                            "experiment_name": run.get("experiment_name", ""),
                            "source": "run",
                        })

        # 3. Check artifact manager for saved models (filesystem fallback)
        with contextlib.suppress(Exception):
            for model_id in self.artifact_manager.list_models():
                if model_id not in seen:
                    with contextlib.suppress(Exception):
                        _, meta = self.artifact_manager.load_model(model_id)
                        parts = model_id.split("_", 1)
                        comparisons.append({
                            "model_type": parts[0] if len(parts) > 0 else model_id,
                            "symbol": parts[1] if len(parts) > 1 else "",
                            "metrics": meta.metrics,
                            "artifact_path": meta.path,
                            "version": meta.version,
                            "source": "artifact",
                        })
                        seen.add(model_id)

        return Result.ok(comparisons)
