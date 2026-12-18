from __future__ import annotations

import importlib

import pytest


class _NoopJobRunRecorder:
    """Keep unit job tests independent from the configured application DB."""

    async def start(self, job_name, params, job_id):  # noqa: ANN001
        return 0.0

    async def finish(self, job_id, job_name, started_mono, result):  # noqa: ANN001
        return None


@pytest.fixture(autouse=True)
def isolate_job_lifecycle_recorder(monkeypatch):
    dispatcher_module = importlib.import_module("jobs.job_dispatcher")
    monkeypatch.setattr(dispatcher_module, "job_run_recorder", _NoopJobRunRecorder())
