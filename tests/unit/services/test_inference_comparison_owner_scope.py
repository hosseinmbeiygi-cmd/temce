"""Tenant isolation for the persisted ML comparison view."""

from __future__ import annotations

import json
import types

import pytest

from core.result import Result
from services.inference_service import InferenceService


class _Scalars:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return _Scalars(self._rows)


class _Session:
    def __init__(self, models, versions):
        self.models = models
        self.versions = versions
        self.statements = []

    async def execute(self, statement):
        self.statements.append(str(statement))
        text = str(statement)
        rows = self.versions if "ml_model_versions" in text else self.models
        if "WHERE" in text and "user_id" in text:
            rows = [row for row in rows if row.user_id == "owner-a"]
        return _Result(rows)


class _Repo:
    def __init__(self, session):
        self._session = session


class _Artifacts:
    def list_models(self):
        return []


class _TrainingService:
    async def list_runs(self):
        return Result.ok([])


def _model(model_id: str, owner_id: str, name: str):
    return types.SimpleNamespace(
        id=model_id,
        user_id=owner_id,
        name=name,
        framework="xgboost",
    )


def _version(model_id: str, owner_id: str, version: str):
    return types.SimpleNamespace(
        model_id=model_id,
        user_id=owner_id,
        stage="production",
        version=version,
        metrics=json.dumps({"accuracy": 0.9}),
        training_run_id="run-1",
        artifact_path="/safe/artifact",
        created_at=None,
    )


@pytest.mark.asyncio
async def test_get_comparison_does_not_return_another_owners_models(monkeypatch):
    session = _Session(
        models=[
            _model("model-a", "owner-a", "xgboost_فولاد"),
            _model("model-b", "owner-b", "xgboost_خودرو"),
        ],
        versions=[
            _version("model-a", "owner-a", "1.0.0"),
            _version("model-b", "owner-b", "1.0.0"),
        ],
    )
    requested_owners = []

    def _get_training_service(owner_id=None):
        requested_owners.append(owner_id)
        return _TrainingService()

    monkeypatch.setattr("services.global_training_service.get_training_service", _get_training_service)

    result = await InferenceService(
        model_repo=_Repo(session),
        artifact_manager=_Artifacts(),
        owner_id="owner-a",
    ).get_comparison()

    assert result.success
    assert [item["symbol"] for item in result.value] == ["فولاد"]
    assert all("user_id" in statement for statement in session.statements)
    assert requested_owners == ["owner-a"]


@pytest.mark.asyncio
async def test_get_comparison_does_not_adopt_private_rows_with_null_tenant(monkeypatch):
    session = _Session(
        models=[_model("model-a", "owner-a", "xgboost_فولاد")],
        versions=[_version("model-a", "owner-a", "1.0.0")],
    )

    monkeypatch.setattr(
        "services.global_training_service.get_training_service",
        lambda owner_id=None, **_: _TrainingService(),
    )

    result = await InferenceService(
        model_repo=_Repo(session),
        artifact_manager=_Artifacts(),
        owner_id="owner-a",
        tenant_id="tenant-a",
    ).get_comparison()

    assert result.success
    assert all("ml_models.tenant_id IS NULL" not in statement for statement in session.statements)
    assert all("ml_model_versions.tenant_id IS NULL" not in statement for statement in session.statements)
