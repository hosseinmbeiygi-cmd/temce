from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jobs.job_context import JobContext


@pytest.mark.asyncio
async def test_drift_job_fails_closed_without_owner_or_version() -> None:
    from jobs.definitions.ml_jobs import ModelDriftObservationJob

    result = await ModelDriftObservationJob().execute(
        JobContext(job_id="job-1", job_name="ModelDriftObservationJob", params={})
    )

    assert result.success is False
    assert "owner" in result.error.lower()


@pytest.mark.asyncio
async def test_drift_job_persists_explicit_observation_for_context_owner(monkeypatch) -> None:
    from jobs.definitions.ml_jobs import ModelDriftObservationJob

    seen: dict[str, object] = {}
    event = SimpleNamespace(id="event-a")

    async def _record(*args, **kwargs):
        seen.update(kwargs)
        return event

    class _Session:
        commit = AsyncMock()

    async def _sessions():
        yield _Session()

    monkeypatch.setattr("services.ml_registry_lifecycle.record_model_drift", _record)
    monkeypatch.setattr("core.database.get_session", _sessions)

    result = await ModelDriftObservationJob().execute(
        JobContext(
            job_id="job-1",
            job_name="ModelDriftObservationJob",
            user_id="owner-a",
            params={
                "version_id": "version-a",
                "model_id": "model-a",
                "drift_score": 0.42,
                "actor_id": "ml-drift-monitor",
                "reason": "scheduled observation",
            },
        )
    )

    assert result.success is True
    assert result.data == {"event_id": "event-a", "drift_score": 0.42, "drifted": True}
    assert seen["owner_id"] == "owner-a"
    assert seen["version_id"] == "version-a"
    assert seen["model_id"] == "model-a"
    assert seen["actor_id"] == "ml-drift-monitor"


@pytest.mark.asyncio
async def test_drift_job_can_compute_score_from_reference_and_new_data(monkeypatch) -> None:
    from jobs.definitions.ml_jobs import ModelDriftObservationJob

    seen: dict[str, object] = {}

    async def _record(*args, **kwargs):
        seen.update(kwargs)
        return SimpleNamespace(id="event-b")

    class _Session:
        commit = AsyncMock()

    async def _sessions():
        yield _Session()

    monkeypatch.setattr("services.ml_registry_lifecycle.record_model_drift", _record)
    monkeypatch.setattr("core.database.get_session", _sessions)

    result = await ModelDriftObservationJob().execute(
        JobContext(
            job_id="job-2",
            job_name="ModelDriftObservationJob",
            user_id="owner-a",
            params={
                "version_id": "version-a",
                "model_id": "model-a",
                "reference_data": [100.0, 100.0],
                "new_data": [120.0, 120.0],
                "reason": "computed observation",
            },
        )
    )

    assert result.success is True
    assert result.data["event_id"] == "event-b"
    assert result.data["drifted"] is True
    assert seen["drift_score"] == pytest.approx(0.2, abs=1e-6)


def test_drift_job_is_exported_for_scheduler_registration() -> None:
    import jobs.definitions as definitions

    assert "ModelDriftObservationJob" in definitions.__all__
    assert definitions.ModelDriftObservationJob.__name__ == "ModelDriftObservationJob"
