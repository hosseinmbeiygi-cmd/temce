"""Tenant isolation for ML artifacts and in-process model loaders."""

from __future__ import annotations

from pathlib import Path

import pytest

from ml.artifacts import ArtifactManager
from ml.types import ModelArtifactMeta


def _meta(model_id: str = "xgboost_فولاد") -> ModelArtifactMeta:
    return ModelArtifactMeta(model_id=model_id, version="v1-private")


def test_private_artifact_is_namespaced_and_not_readable_by_another_owner(tmp_path: Path) -> None:
    owner_a = ArtifactManager(base_dir=str(tmp_path), owner_id="user-a")
    owner_b = ArtifactManager(base_dir=str(tmp_path), owner_id="user-b")

    saved_path = owner_a.save_model({"owner": "a"}, _meta())

    assert "_tenants" in Path(saved_path).parts
    assert owner_a.load_model("xgboost_فولاد")[0] == {"owner": "a"}
    with pytest.raises(FileNotFoundError):
        owner_b.load_model("xgboost_فولاد", version="v1-private")


def test_same_owner_artifacts_are_isolated_between_tenants(tmp_path: Path) -> None:
    tenant_a = ArtifactManager(base_dir=str(tmp_path), owner_id="user-a", tenant_id="tenant-a")
    tenant_b = ArtifactManager(base_dir=str(tmp_path), owner_id="user-a", tenant_id="tenant-b")

    saved_path = tenant_a.save_model({"tenant": "a"}, _meta())

    assert tenant_a.load_model("xgboost_فولاد")[0] == {"tenant": "a"}
    assert tenant_a.base_dir != tenant_b.base_dir
    assert "_tenants" in Path(saved_path).parts
    with pytest.raises(FileNotFoundError):
        tenant_b.load_model("xgboost_فولاد", version="v1-private")


def test_owner_namespace_cannot_escape_artifact_root(tmp_path: Path) -> None:
    manager = ArtifactManager(base_dir=str(tmp_path), owner_id="../../outside")

    assert manager.base_dir.is_relative_to(tmp_path.resolve())
    assert manager.base_dir.parent.name == "_tenants"


def test_owner_rejects_another_owner_artifact_path(tmp_path: Path) -> None:
    owner_a = ArtifactManager(base_dir=str(tmp_path), owner_id="user-a")
    owner_b = ArtifactManager(base_dir=str(tmp_path), owner_id="user-b")

    assert owner_a.is_allowed_artifact_path(owner_a.base_dir / "xgboost_فولاد")
    assert not owner_b.is_allowed_artifact_path(owner_a.base_dir / "xgboost_فولاد")
    assert owner_b.is_allowed_artifact_path(tmp_path / "xgboost_فولاد")


@pytest.mark.asyncio
async def test_model_loader_reads_only_its_owner_artifact(tmp_path: Path) -> None:
    from ml.model_loader import ModelLoader

    ArtifactManager(base_dir=str(tmp_path), owner_id="user-a").save_model({"owner": "a"}, _meta())
    loader_a = ModelLoader(base_dir=str(tmp_path), owner_id="user-a")
    loader_b = ModelLoader(base_dir=str(tmp_path), owner_id="user-b")

    assert await loader_a.get_model("فولاد", "xgboost") == {"owner": "a"}
    assert await loader_b.get_model("فولاد", "xgboost") is None


def test_owner_model_loaders_are_distinct_singletons(monkeypatch) -> None:
    import ml.model_loader as module

    monkeypatch.setattr(module, "_model_loaders", {})
    first_a = module.get_model_loader(owner_id="user-a")
    second_a = module.get_model_loader(owner_id="user-a")
    first_b = module.get_model_loader(owner_id="user-b")

    assert first_a is second_a
    assert first_a is not first_b


def test_model_loaders_are_distinct_between_tenants(monkeypatch) -> None:
    import ml.model_loader as module

    monkeypatch.setattr(module, "_model_loaders", {})
    first = module.get_model_loader(owner_id="user-a", tenant_id="tenant-a")
    same = module.get_model_loader(owner_id="user-a", tenant_id="tenant-a")
    other = module.get_model_loader(owner_id="user-a", tenant_id="tenant-b")

    assert first is same
    assert first is not other


def test_training_and_inference_services_use_owner_and_tenant_namespace() -> None:
    from services.inference_service import InferenceService
    from services.training_service import TrainingService

    trainer = TrainingService(owner_id="user-a", tenant_id="tenant-a")
    inference = InferenceService(owner_id="user-a", tenant_id="tenant-a")

    assert trainer.artifact_manager.owner_id == "user-a"
    assert trainer.artifact_manager.tenant_id == "tenant-a"
    assert inference.artifact_manager.owner_id == "user-a"
    assert inference.artifact_manager.tenant_id == "tenant-a"


def test_inference_dependency_propagates_authenticated_owner() -> None:
    from apps.api.dependencies import TenantContext, get_inference_service

    context = TenantContext(tenant_id="tenant-a", subject_id="user-a", roles=frozenset({"member"}))
    service = get_inference_service(
        session=object(),
        user={"sub": "forged-user", "tenant_id": "tenant-a"},
        context=context,
    )

    assert service.owner_id == "user-a"
    assert service.artifact_manager.owner_id == "user-a"
    assert service.tenant_id == "tenant-a"
    assert service.artifact_manager.tenant_id == "tenant-a"


def test_inference_dependency_uses_trusted_subject_not_token_subject() -> None:
    from apps.api.dependencies import TenantContext, get_inference_service

    context = TenantContext(tenant_id="tenant-a", subject_id="user-a", roles=frozenset({"member"}))
    service = get_inference_service(
        session=object(),
        user={"sub": "forged-user", "tenant_id": "tenant-a"},
        context=context,
    )

    assert service.owner_id == "user-a"
