from __future__ import annotations

import math
from typing import Any

from core.logging import get_logger
from jobs.base_job import BaseJob
from jobs.job_context import JobContext
from jobs.job_result import JobResult
from ml.model_loader import _ALGORITHM_PREFIXES

logger = get_logger(__name__)


class ModelTrainingJob(BaseJob):
    async def execute(self, context: JobContext) -> JobResult:
        # Keep the job aligned with TrainingService.train(model, dataset_config)
        # while accepting the older payload names during the transition.
        model = context.get_param("model")
        if model is None:
            model = context.get_param("model_name", "default")
        dataset_config = context.get_param("dataset_config")
        if dataset_config is None:
            dataset_config = context.get_param("dataset_id", {})
        params = context.get_param("params", {})
        if not isinstance(params, dict):
            return JobResult.failure("params must be an object", job_name=self.name)
        from services.training_service import TrainingService

        service = TrainingService()
        result = await service.train(model=model, dataset_config=dataset_config, **params)
        if result.success:
            # Auto-refresh the ModelLoader cache after the retrain so the
            # next get_model() call serves the fresh artifact, no restart.
            model_name = getattr(model, "name", None) or str(model)
            self._invalidate_after_retrain(model_name, params)
            return JobResult.success_result(job_name=self.name, data={"run_id": result.value})
        return JobResult.failure(str(result.error or "Training failed"), job_name=self.name)

    @staticmethod
    def _invalidate_after_retrain(model_name: str, params: dict[str, Any]) -> None:
        """Evict the freshly-trained model from the ModelLoader LRU cache.

        ``model_name`` is conventionally ``<algorithm>_<symbol>`` (matching the
        artifact dir layout); explicit ``symbol``/``algorithm`` may also be
        passed via ``params``.  Non-fatal on failure.
        """
        symbol = params.get("symbol") if isinstance(params, dict) else None
        algorithm = params.get("algorithm") or params.get("model_type") if isinstance(params, dict) else None

        if not symbol and isinstance(model_name, str):
            # model_name is conventionally ``<algorithm>_<symbol>`` — match the
            # known algorithm prefixes (partition on the first '_' is wrong for
            # names like ``random_forest_وبملت``).
            for maybe_algo in _ALGORITHM_PREFIXES:
                if model_name.startswith(f"{maybe_algo}_"):
                    algorithm = maybe_algo
                    symbol = model_name[len(maybe_algo) + 1:]
                    break

        if not symbol:
            return
        try:
            from ml.model_loader import get_model_loader

            get_model_loader().invalidate(symbol=symbol, algorithm=algorithm)
            logger.info(
                "ModelLoader cache invalidated for %s/%s (auto-refresh after job %s)",
                symbol, algorithm or "all", "model_training",
            )
        except Exception as e:  # pragma: no cover - defensive
            logger.warning("Could not invalidate ModelLoader cache for %s/%s: %s", symbol, algorithm or "all", e)


class BatchInferenceJob(BaseJob):
    async def execute(self, context: JobContext) -> JobResult:
        model_id = context.get_param("model_id", "")
        features_list = context.get_param("features_list")
        if features_list is None:
            instrument_ids = context.get_param("instrument_ids", [])
            features_list = [{"symbol": str(instrument_id)} for instrument_id in instrument_ids]
        if not model_id:
            return JobResult.failure("model_id is required", job_name=self.name)
        if not isinstance(features_list, list):
            return JobResult.failure("features_list must be an array", job_name=self.name)
        from services.inference_service import InferenceService

        service = InferenceService()
        count = 0
        for features in features_list:
            if not isinstance(features, dict):
                return JobResult.failure("each features_list item must be an object", job_name=self.name)
            result = await service.predict(model_id=model_id, features=features)
            if result.success:
                count += 1
        return JobResult.success_result(job_name=self.name, data={"predicted": count})


class ModelEvaluationJob(BaseJob):
    async def execute(self, context: JobContext) -> JobResult:
        training_run_id = context.get_param("training_run_id") or context.get_param("run_id", "")
        if not training_run_id:
            return JobResult.failure("training_run_id is required", job_name=self.name)
        from services.training_service import TrainingService

        service = TrainingService()
        result = await service.get_metrics(str(training_run_id))
        if result.success:
            return JobResult.success_result(job_name=self.name, data={"metrics": result.value})
        return JobResult.failure(str(result.error or "Evaluation failed"), job_name=self.name)


class ModelDriftObservationJob(BaseJob):
    """Persist a point-in-time drift observation for an owned model version.

    The scheduler must provide ``JobContext.user_id``. The job deliberately
    does not promote, demote, or rollback a model; an independent approval
    workflow owns those mutations.
    """

    async def execute(self, context: JobContext) -> JobResult:
        owner_id = (context.user_id or "").strip()
        version_id = str(context.get_param("version_id", "") or "").strip()
        model_id = str(context.get_param("model_id", "") or "").strip()
        reason = str(context.get_param("reason", "scheduled drift observation") or "").strip()
        actor_id = str(context.get_param("actor_id", "ml-drift-monitor") or "").strip()

        if not owner_id:
            return JobResult.failure("owner context.user_id is required", job_name=self.name)
        if not version_id or not model_id:
            return JobResult.failure("version_id and model_id are required", job_name=self.name)
        if not reason or not actor_id:
            return JobResult.failure("reason and actor_id are required", job_name=self.name)

        score = context.get_param("drift_score")
        drifted: bool
        if score is None:
            reference_data = context.get_param("reference_data")
            new_data = context.get_param("new_data")
            if reference_data is None or new_data is None:
                return JobResult.failure(
                    "drift_score or both reference_data and new_data are required",
                    job_name=self.name,
                )
            try:
                from ml.inference.drift_detector import DriftDetector

                detected = DriftDetector(reference_data).detect_drift(new_data)
                score = detected["drift_score"]
                drifted = bool(detected["drifted"])
            except Exception as exc:
                return JobResult.failure(f"drift calculation failed: {exc}", job_name=self.name)
        else:
            try:
                score = float(score)
            except (TypeError, ValueError):
                return JobResult.failure("drift_score must be numeric", job_name=self.name)
            if not math.isfinite(score):
                return JobResult.failure("drift_score must be finite", job_name=self.name)
            drifted = score > 0.1

        try:
            from core.database import get_session
            from services.ml_registry_lifecycle import record_model_drift

            session_obtained = False
            async for session in get_session():
                session_obtained = True
                event = await record_model_drift(
                    session,
                    version_id=version_id,
                    model_id=model_id,
                    owner_id=owner_id,
                    actor_id=actor_id,
                    drift_score=float(score),
                    reason=reason,
                )
                await session.commit()
                return JobResult.success_result(
                    job_name=self.name,
                    data={
                        "event_id": event.id,
                        "drift_score": float(score),
                        "drifted": drifted,
                    },
                )
            if not session_obtained:
                return JobResult.failure("Could not obtain DB session", job_name=self.name)
        except Exception as exc:
            logger.exception("ModelDriftObservationJob failed")
            return JobResult.failure(str(exc), job_name=self.name)

        return JobResult.failure("Drift observation was not persisted", job_name=self.name)


class MlArtifactLifecycleJob(BaseJob):
    """M2: prune stale ml_artifacts (keep 3 latest per algo, >90d)."""

    async def execute(self, context: JobContext) -> JobResult:
        keep = int(context.get_param("keep_latest", 3))
        max_age = int(context.get_param("max_age_days", 90))
        dry_run = bool(context.get_param("dry_run", False))
        from services.ml_lifecycle_service import prune_ml_artifacts

        result = prune_ml_artifacts(keep_latest=keep, max_age_days=max_age, dry_run=dry_run)
        return JobResult.success_result(job_name=self.name, data=result)
