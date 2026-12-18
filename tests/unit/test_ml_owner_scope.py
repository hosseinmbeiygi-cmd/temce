from __future__ import annotations

import importlib.util
import inspect
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from models.ml import MlPredictionModel, MlTrainingRunModel


def _load_migration():
    path = Path(__file__).parents[2] / "migrations" / "versions" / "0148_ml_user_scope.py"
    spec = importlib.util.spec_from_file_location("migration_0148", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_ml_private_rows_have_nullable_owner_for_legacy_data() -> None:
    assert MlPredictionModel.__table__.c.user_id.nullable is True
    assert MlPredictionModel.__table__.c.user_id.index is True
    assert MlTrainingRunModel.__table__.c.user_id.nullable is True
    assert MlTrainingRunModel.__table__.c.user_id.index is True


def test_ml_training_runs_have_nullable_tenant_for_legacy_data() -> None:
    assert MlTrainingRunModel.__table__.c.tenant_id.nullable is True
    assert MlTrainingRunModel.__table__.c.tenant_id.index is True


def test_ml_predictions_have_nullable_tenant_for_legacy_data() -> None:
    assert "tenant_id" in MlPredictionModel.__table__.c
    assert MlPredictionModel.__table__.c.tenant_id.nullable is True
    assert MlPredictionModel.__table__.c.tenant_id.index is True


def test_ml_prediction_tenant_scope_migration_is_additive_and_reversible(monkeypatch) -> None:
    path = Path(__file__).parents[2] / "migrations" / "versions" / "0191_ml_prediction_tenant_scope.py"
    assert path.exists()
    spec = importlib.util.spec_from_file_location("migration_0191", path)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    executed: list[str] = []
    monkeypatch.setattr(migration, "op", SimpleNamespace(execute=lambda statement: executed.append(str(statement))))
    migration.upgrade()
    upgrade_sql = "\n".join(executed)
    assert migration.revision == "0191_ml_prediction_tenant_scope"
    assert migration.down_revision == "0190_ml_registry_tenant_scope"
    assert "ml_predictions" in upgrade_sql
    assert "ix_ml_predictions_tenant_id" in upgrade_sql

    executed.clear()
    migration.downgrade()
    downgrade_sql = "\n".join(executed)
    assert "DROP INDEX IF EXISTS ix_ml_predictions_tenant_id" in downgrade_sql
    assert "DROP COLUMN IF EXISTS tenant_id" in downgrade_sql


def test_ml_registry_rows_have_nullable_owner_for_public_legacy_data() -> None:
    from models.ml import MlModelModel, MlModelVersionModel

    assert MlModelModel.__table__.c.user_id.nullable is True
    assert MlModelModel.__table__.c.user_id.index is True
    assert MlModelVersionModel.__table__.c.user_id.nullable is True
    assert MlModelVersionModel.__table__.c.user_id.index is True


def test_ml_registry_rows_have_nullable_tenant_for_legacy_data() -> None:
    from models.ml import MlModelLifecycleEventModel, MlModelModel, MlModelVersionModel

    for model in (MlModelModel, MlModelVersionModel, MlModelLifecycleEventModel):
        assert "tenant_id" in model.__table__.c
        assert model.__table__.c.tenant_id.nullable is True
        assert model.__table__.c.tenant_id.index is True


def test_ml_registry_tenant_scope_migration_is_additive_and_reversible(monkeypatch) -> None:
    path = Path(__file__).parents[2] / "migrations" / "versions" / "0190_ml_registry_tenant_scope.py"
    assert path.exists()
    spec = importlib.util.spec_from_file_location("migration_0190", path)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    executed: list[str] = []
    monkeypatch.setattr(migration, "op", SimpleNamespace(execute=lambda statement: executed.append(str(statement))))
    migration.upgrade()
    upgrade_sql = "\n".join(executed)
    assert migration.revision == "0190_ml_registry_tenant_scope"
    assert migration.down_revision == "0189_ml_training_run_tenant_scope"
    assert "ml_models" in upgrade_sql
    assert "ml_model_versions" in upgrade_sql
    assert "ml_model_lifecycle_events" in upgrade_sql
    assert "ix_ml_models_tenant_id" in upgrade_sql
    assert "ix_ml_model_versions_tenant_id" in upgrade_sql
    assert "ix_ml_model_lifecycle_events_tenant_id" in upgrade_sql

    executed.clear()
    migration.downgrade()
    downgrade_sql = "\n".join(executed)
    assert "DROP INDEX IF EXISTS ix_ml_models_tenant_id" in downgrade_sql
    assert "DROP INDEX IF EXISTS ix_ml_model_versions_tenant_id" in downgrade_sql
    assert "DROP INDEX IF EXISTS ix_ml_model_lifecycle_events_tenant_id" in downgrade_sql
    assert "DROP COLUMN IF EXISTS tenant_id" in downgrade_sql


def test_ml_registry_owner_scope_migration_is_additive_and_reversible(monkeypatch) -> None:
    path = Path(__file__).parents[2] / "migrations" / "versions" / "0149_ml_registry_user_scope.py"
    spec = importlib.util.spec_from_file_location("migration_0149", path)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    executed: list[str] = []
    monkeypatch.setattr(migration, "op", SimpleNamespace(execute=lambda statement: executed.append(str(statement))))
    migration.upgrade()
    upgrade_sql = "\n".join(executed)
    assert migration.revision == "0149"
    assert migration.down_revision == "0148"
    assert "ml_models" in upgrade_sql
    assert "ml_model_versions" in upgrade_sql
    assert "ix_ml_models_user_id" in upgrade_sql
    assert "ix_ml_model_versions_user_id" in upgrade_sql

    executed.clear()
    migration.downgrade()
    downgrade_sql = "\n".join(executed)
    assert "DROP INDEX IF EXISTS ix_ml_models_user_id" in downgrade_sql
    assert "DROP INDEX IF EXISTS ix_ml_model_versions_user_id" in downgrade_sql
    assert "DROP COLUMN IF EXISTS user_id" in downgrade_sql


def test_ml_owner_scope_migration_is_additive_and_reversible(monkeypatch) -> None:
    migration = _load_migration()
    executed: list[str] = []
    monkeypatch.setattr(migration, "op", SimpleNamespace(execute=lambda statement: executed.append(str(statement))))

    migration.upgrade()
    upgrade_sql = "\n".join(executed)
    assert migration.revision == "0148"
    assert migration.down_revision == "0147"
    assert "ml_predictions" in upgrade_sql
    assert "ml_training_runs" in upgrade_sql
    assert "ix_ml_predictions_user_id" in upgrade_sql
    assert "ix_ml_training_runs_user_id" in upgrade_sql

    executed.clear()
    migration.downgrade()
    downgrade_sql = "\n".join(executed)
    assert "DROP INDEX IF EXISTS ix_ml_predictions_user_id" in downgrade_sql
    assert "DROP INDEX IF EXISTS ix_ml_training_runs_user_id" in downgrade_sql
    assert "DROP COLUMN IF EXISTS user_id" in downgrade_sql


def test_ml_training_run_tenant_scope_migration_is_additive_and_reversible(monkeypatch) -> None:
    path = Path(__file__).parents[2] / "migrations" / "versions" / "0189_ml_training_run_tenant_scope.py"
    spec = importlib.util.spec_from_file_location("migration_0189", path)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    executed: list[str] = []
    monkeypatch.setattr(migration, "op", SimpleNamespace(execute=lambda statement: executed.append(str(statement))))
    migration.upgrade()
    upgrade_sql = "\n".join(executed)
    assert migration.revision == "0189_ml_training_run_tenant_scope"
    assert migration.down_revision == "0188_gold_position_tenant_scope"
    assert "ADD COLUMN IF NOT EXISTS tenant_id" in upgrade_sql
    assert "ix_ml_training_runs_tenant_id" in upgrade_sql

    executed.clear()
    migration.downgrade()
    downgrade_sql = "\n".join(executed)
    assert "DROP INDEX IF EXISTS ix_ml_training_runs_tenant_id" in downgrade_sql
    assert "DROP COLUMN IF EXISTS tenant_id" in downgrade_sql


@pytest.mark.asyncio
async def test_prediction_repository_persists_and_reads_only_owner_rows() -> None:
    from repositories.prediction_repository import PredictionRepository

    session = MagicMock()
    session.add_all = MagicMock()
    session.flush = AsyncMock()
    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=result)

    repository = PredictionRepository(session=session, owner_id="user-a")
    await repository.save_batch([{"batch_id": "batch-1", "symbol": "فولاد", "model_type": "xgboost"}])

    persisted = session.add_all.call_args.args[0][0]
    assert persisted.user_id == "user-a"

    await repository.list_recent(symbol="فولاد")
    statement = session.execute.await_args.args[0]
    assert "ml_predictions.user_id" in str(statement)


@pytest.mark.asyncio
async def test_prediction_repository_scopes_rows_to_authenticated_tenant() -> None:
    from repositories.prediction_repository import PredictionRepository

    assert "tenant_id" in inspect.signature(PredictionRepository).parameters
    session = MagicMock()
    session.add_all = MagicMock()
    session.flush = AsyncMock()
    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=result)

    repository = PredictionRepository(session=session, owner_id="user-a", tenant_id="tenant-a")
    await repository.save_batch([{"batch_id": "batch-1", "symbol": "فولاد", "model_type": "xgboost"}])
    persisted = session.add_all.call_args.args[0][0]
    assert persisted.user_id == "user-a"
    assert persisted.tenant_id == "tenant-a"

    await repository.list_recent(symbol="فولاد")
    statement = session.execute.await_args.args[0]
    assert "ml_predictions.tenant_id" in str(statement)


def test_training_service_registry_isolated_by_owner(monkeypatch) -> None:
    from services import global_training_service as module

    monkeypatch.setattr(module, "_services", {})
    first_a = module.get_training_service("user-a")
    second_a = module.get_training_service("user-a")
    first_b = module.get_training_service("user-b")

    assert first_a is second_a
    assert first_a is not first_b
    assert first_a is not module.get_training_service()


def test_training_service_registry_isolated_by_tenant(monkeypatch) -> None:
    from services import global_training_service as module

    monkeypatch.setattr(module, "_services", {})
    first = module.get_training_service("user-a", tenant_id="tenant-a")
    same = module.get_training_service("user-a", tenant_id="tenant-a")
    other = module.get_training_service("user-a", tenant_id="tenant-b")

    assert first is same
    assert first is not other


@pytest.mark.asyncio
async def test_ml_list_predictions_passes_authenticated_owner_to_repository(monkeypatch) -> None:
    from apps.api.endpoints import ml

    seen: dict[str, str | None] = {}

    class _Repo:
        def __init__(self, session, owner_id=None, tenant_id=None):
            seen["owner_id"] = owner_id
            seen["tenant_id"] = tenant_id

        async def list_recent(self, limit=1000, symbol=None):
            from core.result import Result

            return Result.ok([])

    monkeypatch.setattr("repositories.prediction_repository.PredictionRepository", _Repo)
    response = await ml.list_predictions(
        session=MagicMock(),
        user={"sub": "user-a"},
        context=SimpleNamespace(tenant_id="tenant-a"),
    )

    assert response.success is True
    assert seen["owner_id"] == "user-a"
    assert seen["tenant_id"] == "tenant-a"


@pytest.mark.asyncio
async def test_ml_list_predictions_passes_authenticated_tenant_to_repository(monkeypatch) -> None:
    from apps.api.endpoints import ml

    seen: dict[str, str | None] = {}

    class _Repo:
        def __init__(self, session, owner_id=None, tenant_id=None):
            seen["owner_id"] = owner_id
            seen["tenant_id"] = tenant_id

        async def list_recent(self, limit=1000, symbol=None):
            from core.result import Result

            return Result.ok([])

    monkeypatch.setattr("repositories.prediction_repository.PredictionRepository", _Repo)
    response = await ml.list_predictions(
        session=MagicMock(),
        user={"sub": "user-a"},
        context=SimpleNamespace(tenant_id="tenant-a"),
    )

    assert response.success is True
    assert seen == {"owner_id": "user-a", "tenant_id": "tenant-a"}


@pytest.mark.asyncio
async def test_ml_train_passes_authenticated_tenant_to_training_service(monkeypatch) -> None:
    from apps.api.endpoints import ml
    from core.result import Result
    from schemas.api.ml import MlTrainRequest

    seen: dict[str, str | None] = {}

    class _Trainer:
        def __init__(self, quote_repo=None, owner_id=None, tenant_id=None):
            seen["owner_id"] = owner_id
            seen["tenant_id"] = tenant_id

        async def train_with_db_data(self, **kwargs):
            return Result.fail("no validated data")

    monkeypatch.setattr("services.training_service.TrainingService", _Trainer)
    response = await ml.train(
        body=MlTrainRequest(symbols=["فولاد"]),
        session=MagicMock(),
        service=MagicMock(),
        user={"sub": "user-a"},
        context=SimpleNamespace(tenant_id="tenant-a"),
    )

    assert response.success is False
    assert seen == {"owner_id": "user-a", "tenant_id": "tenant-a"}


@pytest.mark.asyncio
async def test_ml_train_all_passes_authenticated_tenant_to_training_service(monkeypatch) -> None:
    from apps.api.endpoints import ml
    from core.result import Result
    from schemas.api.ml import MlTrainRequest

    seen: dict[str, str | None] = {}

    class _InstrumentRepo:
        def __init__(self, session):
            pass

        async def list(self, page=1, page_size=10000):
            return Result.fail("no test instruments")

    class _Trainer:
        def __init__(self, quote_repo=None, owner_id=None, tenant_id=None):
            seen["owner_id"] = owner_id
            seen["tenant_id"] = tenant_id
            self._runs = {}

        async def train_with_db_data(self, **kwargs):
            return Result.fail("no validated data")

    monkeypatch.setattr("apps.api.endpoints.ml.InstrumentRepository", _InstrumentRepo)
    monkeypatch.setattr("services.training_service.TrainingService", _Trainer)
    monkeypatch.setattr(
        "services.global_training_service.get_training_service",
        lambda owner_id=None, *, tenant_id=None: _Trainer(owner_id=owner_id, tenant_id=tenant_id),
    )

    response = await ml.train_all(
        body=MlTrainRequest(symbols=["فولاد"]),
        session=MagicMock(),
        user={"sub": "user-a"},
        context=SimpleNamespace(tenant_id="tenant-a"),
    )

    assert response.success is True
    assert seen == {"owner_id": "user-a", "tenant_id": "tenant-a"}


@pytest.mark.asyncio
async def test_ml_run_listing_filters_database_rows_by_authenticated_owner() -> None:
    from apps.api.endpoints.ml import _db_list_runs

    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)

    assert await _db_list_runs(session, owner_id="user-a") is None
    statement = session.execute.await_args.args[0]
    assert "ml_training_runs.user_id" in str(statement)


@pytest.mark.asyncio
async def test_ml_run_listing_filters_database_rows_by_authenticated_tenant() -> None:
    from apps.api.endpoints.ml import _db_list_runs

    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)

    assert await _db_list_runs(session, owner_id="user-a", tenant_id="tenant-a") is None
    statement = session.execute.await_args.args[0]
    assert "ml_training_runs.tenant_id" in str(statement)


@pytest.mark.asyncio
async def test_ml_model_listing_filters_database_rows_by_authenticated_owner() -> None:
    from apps.api.endpoints.ml import _db_list_models

    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)

    assert await _db_list_models(session, owner_id="user-a") is None
    statement = session.execute.await_args.args[0]
    assert "ml_models.user_id" in str(statement)


@pytest.mark.asyncio
async def test_ml_model_listing_filters_database_rows_by_authenticated_tenant() -> None:
    from apps.api.endpoints.ml import _db_list_models

    model_result = MagicMock()
    model_result.scalars.return_value.all.return_value = [SimpleNamespace(
        id="model-a",
        name="private-model",
        task="classification",
        framework="sklearn",
        latest_version="1.0.0",
        description=None,
        tags=None,
        created_at=None,
    )]
    version_result = MagicMock()
    version_result.scalars.return_value.all.return_value = []
    session = MagicMock()
    session.execute = AsyncMock(side_effect=[model_result, version_result])

    assert await _db_list_models(session, owner_id="user-a", tenant_id="tenant-a")
    statements = [call.args[0] for call in session.execute.await_args_list]
    rendered = "\n".join(str(statement) for statement in statements)
    assert "ml_models.tenant_id" in rendered
    assert "ml_model_versions.tenant_id" in rendered
    assert "ml_models.tenant_id IS NULL" not in rendered
    assert "ml_model_versions.tenant_id IS NULL" not in rendered


@pytest.mark.asyncio
async def test_ml_registry_lookup_filters_database_rows_by_authenticated_owner() -> None:
    from ml.types import FeatureMatrix
    from services.inference_service import InferenceService

    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)
    repo = SimpleNamespace(_session=session)
    service = InferenceService(model_repo=repo, owner_id="user-a")

    assert await service._load_from_db_registry("xgboost_فولاد", FeatureMatrix(data=[])) is None
    statement = session.execute.await_args.args[0]
    assert "ml_model_versions.user_id" in str(statement)


@pytest.mark.asyncio
async def test_ml_registry_lookup_filters_database_rows_by_authenticated_tenant() -> None:
    from ml.types import FeatureMatrix
    from services.inference_service import InferenceService

    assert "tenant_id" in inspect.signature(InferenceService).parameters
    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)
    repo = SimpleNamespace(_session=session)
    service = InferenceService(model_repo=repo, owner_id="user-a", tenant_id="tenant-a")

    assert await service._load_from_db_registry("xgboost_فولاد", FeatureMatrix(data=[])) is None
    statement = session.execute.await_args.args[0]
    assert "ml_model_versions.tenant_id" in str(statement)
    assert "ml_model_versions.tenant_id IS NULL" not in str(statement)


@pytest.mark.asyncio
async def test_ml_repository_scopes_reads_and_writes_to_authenticated_owner() -> None:
    from repositories.ml_repository import MlModel, MlRepository

    session = MagicMock()
    session.add = MagicMock()
    session.flush = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = None
    session.execute = AsyncMock(return_value=result)

    repository = MlRepository(session=session, owner_id="user-a")
    await repository.get_model("model-a")
    read_statement = session.execute.await_args.args[0]
    assert "ml_models.user_id" in str(read_statement)

    entity = MlModel(id="model-a", name="private-model")
    saved = await repository.save_model(entity)
    persisted = session.add.call_args.args[0]
    assert persisted.user_id == "user-a"
    assert saved.success is True


@pytest.mark.asyncio
async def test_ml_repository_scopes_registry_reads_and_writes_to_authenticated_tenant() -> None:
    from repositories.ml_repository import MlModel, MlRepository

    assert "tenant_id" in inspect.signature(MlRepository).parameters
    session = MagicMock()
    session.add = MagicMock()
    session.flush = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = None
    session.execute = AsyncMock(return_value=result)

    repository = MlRepository(session=session, owner_id="user-a", tenant_id="tenant-a")
    await repository.get_model("model-a")
    read_statement = session.execute.await_args.args[0]
    assert "ml_models.tenant_id" in str(read_statement)

    saved = await repository.save_model(MlModel(id="model-a", name="private-model"))
    persisted = session.add.call_args.args[0]
    assert persisted.user_id == "user-a"
    assert persisted.tenant_id == "tenant-a"
    assert saved.success is True


@pytest.mark.asyncio
async def test_ml_private_scope_does_not_adopt_null_tenant_rows() -> None:
    from repositories.ml_repository import MlRepository

    session = MagicMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = None
    session.execute = AsyncMock(return_value=result)

    await MlRepository(session=session, owner_id="user-a", tenant_id="tenant-a").get_model("model-a")

    statement = str(session.execute.await_args.args[0])
    assert "ml_models.tenant_id" in statement
    assert "ml_models.tenant_id IS NULL" not in statement


@pytest.mark.asyncio
async def test_prediction_scope_does_not_adopt_null_tenant_rows() -> None:
    from repositories.prediction_repository import PredictionRepository

    session = MagicMock()
    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=result)

    await PredictionRepository(
        session=session, owner_id="user-a", tenant_id="tenant-a"
    ).list_recent()

    statement = str(session.execute.await_args.args[0])
    assert "ml_predictions.tenant_id" in statement
    assert "ml_predictions.tenant_id IS NULL" not in statement


@pytest.mark.asyncio
async def test_ml_repository_delete_requires_owner_and_cannot_delete_public_model() -> None:
    from repositories.ml_repository import MlRepository

    session = MagicMock()
    session.delete = AsyncMock()
    session.execute = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = None
    session.execute.return_value = result

    repository = MlRepository(session=session, owner_id="user-a")
    response = await repository.delete_model("model-a")

    statement = session.execute.await_args.args[0]
    assert "ml_models.user_id" in str(statement)
    assert response.success is False
