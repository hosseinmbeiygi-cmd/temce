from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest


def _load_migration():
    path = Path(__file__).parents[2] / "migrations" / "versions" / "0151_ml_lifecycle_events.py"
    spec = importlib.util.spec_from_file_location("migration_0151", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_lifecycle_event_model_is_owner_and_actor_scoped() -> None:
    from models.ml import MlModelLifecycleEventModel

    table = MlModelLifecycleEventModel.__table__
    assert table.c.owner_id.nullable is True
    assert table.c.owner_id.index is True
    assert table.c.actor_id.nullable is False
    assert table.c.action.nullable is False
    assert table.c.model_version_id.index is True


def test_lifecycle_event_model_has_nullable_tenant_scope() -> None:
    from models.ml import MlModelLifecycleEventModel

    assert MlModelLifecycleEventModel.__table__.c.tenant_id.nullable is True
    assert MlModelLifecycleEventModel.__table__.c.tenant_id.index is True


def test_ml_lifecycle_events_migration_is_additive_and_reversible(monkeypatch) -> None:
    migration = _load_migration()
    executed: list[str] = []
    monkeypatch.setattr(migration, "op", SimpleNamespace(execute=lambda statement: executed.append(str(statement))))

    migration.upgrade()
    upgrade_sql = "\n".join(executed)
    assert migration.revision == "0151"
    assert migration.down_revision == "0150"
    assert "ml_model_lifecycle_events" in upgrade_sql
    assert "ix_ml_model_lifecycle_events_owner_id" in upgrade_sql
    assert "ix_ml_model_lifecycle_events_model_version_id" in upgrade_sql

    executed.clear()
    migration.downgrade()
    assert "DROP TABLE IF EXISTS ml_model_lifecycle_events" in "\n".join(executed)


@pytest.mark.asyncio
async def test_transition_is_owner_scoped_and_records_append_only_event() -> None:
    from services.ml_registry_lifecycle import transition_model_version

    version = SimpleNamespace(id="version-a", model_id="model-a", user_id="owner-a", stage="staging")
    result = MagicMock()
    result.scalar_one_or_none.return_value = version
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)
    session.flush = AsyncMock()

    updated = await transition_model_version(
        session,
        version_id="version-a",
        owner_id="owner-a",
        actor_id="operator-a",
        approval_actor_id="approver-b",
        target_stage="production",
        reason="approved after isolated validation",
        metrics={"f1": 0.91},
    )

    assert updated == "production"
    assert version.stage == "production"
    assert session.add.call_count == 2
    approval = session.add.call_args_list[0].args[0]
    assert approval.action == "approval"
    assert approval.actor_id == "approver-b"
    event = session.add.call_args_list[1].args[0]
    assert event.owner_id == "owner-a"
    assert event.actor_id == "operator-a"
    assert event.action == "stage_transition"
    assert event.from_stage == "staging"
    assert event.to_stage == "production"
    assert json.loads(event.metrics_json) == {"f1": 0.91}
    session.flush.assert_awaited_once()
    statement = session.execute.await_args.args[0]
    assert "ml_model_versions.user_id" in str(statement)
    assert statement._for_update_arg is not None


@pytest.mark.asyncio
async def test_transition_is_tenant_scoped_and_stamps_audit_events() -> None:
    from services.ml_registry_lifecycle import transition_model_version

    version = SimpleNamespace(id="version-a", model_id="model-a", user_id="owner-a", stage="staging")
    result = MagicMock()
    result.scalar_one_or_none.return_value = version
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)
    session.flush = AsyncMock()

    updated = await transition_model_version(
        session,
        version_id="version-a",
        owner_id="owner-a",
        tenant_id="tenant-a",
        actor_id="operator-a",
        approval_actor_id="approver-b",
        target_stage="production",
        reason="approved in the same tenant",
    )

    assert updated == "production"
    assert session.add.call_args_list[0].args[0].tenant_id == "tenant-a"
    assert session.add.call_args_list[1].args[0].tenant_id == "tenant-a"
    statement = session.execute.await_args.args[0]
    assert "ml_model_versions.tenant_id" in str(statement)


@pytest.mark.asyncio
async def test_transition_rejects_cross_owner_or_missing_version() -> None:
    from services.ml_registry_lifecycle import LifecycleTransitionError, transition_model_version

    result = MagicMock()
    result.scalar_one_or_none.return_value = None
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)
    session.flush = AsyncMock()

    with pytest.raises(LifecycleTransitionError, match="not found or not owned"):
        await transition_model_version(
            session,
            version_id="version-b",
            owner_id="owner-a",
            actor_id="operator-a",
            target_stage="production",
            reason="must not cross owner boundary",
        )

    session.add.assert_not_called()
    session.flush.assert_not_awaited()
    assert "ml_model_versions.user_id" in str(session.execute.await_args.args[0])


@pytest.mark.asyncio
async def test_transition_rejects_direct_development_to_production() -> None:
    from services.ml_registry_lifecycle import LifecycleTransitionError, transition_model_version

    version = SimpleNamespace(id="version-a", model_id="model-a", user_id="owner-a", stage="development")
    result = MagicMock()
    result.scalar_one_or_none.return_value = version
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)
    session.flush = AsyncMock()

    with pytest.raises(LifecycleTransitionError, match="invalid model stage transition"):
        await transition_model_version(
            session,
            version_id="version-a",
            owner_id="owner-a",
            actor_id="operator-a",
            target_stage="production",
            reason="direct production must be blocked",
        )

    assert version.stage == "development"
    session.add.assert_not_called()
    session.flush.assert_not_awaited()


@pytest.mark.asyncio
async def test_production_transition_requires_distinct_human_approval() -> None:
    from services.ml_registry_lifecycle import LifecycleTransitionError, transition_model_version

    version = SimpleNamespace(id="version-a", model_id="model-a", user_id="owner-a", stage="staging")
    result = MagicMock()
    result.scalar_one_or_none.return_value = version
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)
    session.flush = AsyncMock()

    with pytest.raises(LifecycleTransitionError, match="approval_actor_id is required"):
        await transition_model_version(
            session,
            version_id="version-a",
            owner_id="owner-a",
            actor_id="operator-a",
            target_stage="production",
            reason="production requires independent approval",
        )

    assert version.stage == "staging"
    session.add.assert_not_called()
    session.flush.assert_not_awaited()


@pytest.mark.asyncio
async def test_production_transition_rejects_self_approval() -> None:
    from services.ml_registry_lifecycle import LifecycleTransitionError, transition_model_version

    version = SimpleNamespace(id="version-a", model_id="model-a", user_id="owner-a", stage="staging")
    result = MagicMock()
    result.scalar_one_or_none.return_value = version
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)
    session.flush = AsyncMock()

    with pytest.raises(LifecycleTransitionError, match="must differ"):
        await transition_model_version(
            session,
            version_id="version-a",
            owner_id="owner-a",
            actor_id="operator-a",
            approval_actor_id="operator-a",
            target_stage="production",
            reason="self approval must be blocked",
        )

    assert version.stage == "staging"
    session.add.assert_not_called()
    session.flush.assert_not_awaited()


@pytest.mark.asyncio
async def test_rollback_requires_independent_approval_and_uses_allowed_target() -> None:
    from services.ml_registry_lifecycle import rollback_model_version

    version = SimpleNamespace(id="version-a", model_id="model-a", user_id="owner-a", stage="production")
    result = MagicMock()
    result.scalar_one_or_none.return_value = version
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)
    session.flush = AsyncMock()

    updated = await rollback_model_version(
        session,
        version_id="version-a",
        owner_id="owner-a",
        actor_id="operator-a",
        approval_actor_id="approver-b",
        reason="drift review approved rollback",
        target_stage="archived",
    )

    assert updated == "archived"
    assert version.stage == "archived"
    assert session.add.call_count == 2
    assert session.add.call_args_list[0].args[0].action == "approval"
    assert session.add.call_args_list[1].args[0].to_stage == "archived"
    session.flush.assert_awaited_once()


@pytest.mark.asyncio
async def test_record_drift_rejects_non_finite_values_and_does_not_auto_rollback() -> None:
    from services.ml_registry_lifecycle import LifecycleTransitionError, record_model_drift

    session = MagicMock()
    session.flush = AsyncMock()

    with pytest.raises(LifecycleTransitionError, match="finite"):
        await record_model_drift(
            session,
            version_id="version-a",
            model_id="model-a",
            owner_id="owner-a",
            actor_id="monitor-a",
            drift_score=math.nan,
            reason="monitoring observation",
        )

    session.add.assert_not_called()
    session.flush.assert_not_awaited()


@pytest.mark.asyncio
async def test_record_drift_persists_observation_without_changing_stage() -> None:
    from services.ml_registry_lifecycle import record_model_drift

    version = SimpleNamespace(id="version-a", model_id="model-a", user_id="owner-a", stage="production")
    result = MagicMock()
    result.scalar_one_or_none.return_value = version
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)
    session.flush = AsyncMock()

    event = await record_model_drift(
        session,
        version_id="version-a",
        model_id="model-a",
        owner_id="owner-a",
        actor_id="monitor-a",
        drift_score=0.42,
        reason="scheduled monitoring observation",
    )

    assert event.action == "drift_observed"
    assert event.drift_score == 0.42
    assert event.to_stage is None
    session.flush.assert_awaited_once()
    assert "ml_model_versions.user_id" in str(session.execute.await_args.args[0])
