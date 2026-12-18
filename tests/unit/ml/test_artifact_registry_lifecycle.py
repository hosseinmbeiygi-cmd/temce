"""Lifecycle guardrails for the in-process artifact registry."""

from __future__ import annotations

from ml.registry import ModelRegistry
from ml.types import ModelArtifactMeta


def _registry() -> tuple[ModelRegistry, str]:
    registry = ModelRegistry()
    model_id = "xgboost_فولاد"
    registry.register(ModelArtifactMeta(model_id=model_id, version="v1"))
    return registry, model_id


def test_artifact_registry_requires_staging_before_production() -> None:
    registry, model_id = _registry()

    assert registry.promote(model_id, "v1", "production") is False
    assert registry.get(model_id, "v1").stage == "development"

    assert registry.promote(model_id, "v1", "staging") is True
    assert registry.promote(model_id, "v1", "production") is True
    assert registry.get_production(model_id).version == "v1"


def test_artifact_registry_rejects_unknown_or_backward_stage() -> None:
    registry, model_id = _registry()

    assert registry.promote(model_id, "v1", "not-a-stage") is False
    assert registry.promote(model_id, "v1", "staging") is True
    assert registry.promote(model_id, "v1", "production") is True
    assert registry.promote(model_id, "v1", "staging") is False
