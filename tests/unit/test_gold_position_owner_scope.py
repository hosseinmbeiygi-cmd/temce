from __future__ import annotations

import importlib.util
import inspect
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from models.gold import GoldFuturesPositionModel


def _load_migration():
    path = Path(__file__).parents[2] / "migrations" / "versions" / "0146_gold_position_user_scope.py"
    spec = importlib.util.spec_from_file_location("migration_0146", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_gold_futures_position_has_nullable_owner_for_legacy_rows() -> None:
    column = GoldFuturesPositionModel.__table__.c.user_id

    assert column.nullable is True
    assert column.index is True


def test_gold_futures_position_has_nullable_tenant_scope_for_legacy_rows() -> None:
    column = GoldFuturesPositionModel.__table__.c.tenant_id

    assert column.nullable is True
    assert column.index is True


@pytest.mark.asyncio
async def test_gold_position_list_scopes_by_owner() -> None:
    from services.gold.position_service import GoldFuturesPositionService

    result = MagicMock(scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[]))))
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)

    await GoldFuturesPositionService(session, owner_id="user-a").list_positions()

    assert "gold_futures_positions.user_id" in str(session.execute.await_args.args[0])


@pytest.mark.asyncio
async def test_gold_position_list_scopes_by_owner_and_tenant() -> None:
    from services.gold.position_service import GoldFuturesPositionService

    result = MagicMock(scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[]))))
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)

    await GoldFuturesPositionService(
        session,
        owner_id="user-a",
        tenant_id="tenant-a",
    ).list_positions()

    statement = str(session.execute.await_args.args[0])
    assert "gold_futures_positions.user_id" in statement
    assert "gold_futures_positions.tenant_id" in statement
    assert "gold_futures_positions.tenant_id IS NULL" not in statement


@pytest.mark.asyncio
async def test_gold_position_open_persists_tenant() -> None:
    from services.gold.position_service import GoldFuturesPositionService

    session = MagicMock()
    session.commit = AsyncMock()
    service = GoldFuturesPositionService(
        session,
        owner_id="user-a",
        tenant_id="tenant-a",
    )

    await service.open_position(
        contract_symbol="GOLD",
        position_type="LONG",
        entry_price=100.0,
        quantity=1,
    )

    position = session.add.call_args.args[0]
    assert position.user_id == "user-a"
    assert position.tenant_id == "tenant-a"


def test_gold_position_scope_migration_is_reversible(monkeypatch) -> None:
    migration = _load_migration()
    executed: list[str] = []
    monkeypatch.setattr(migration, "op", SimpleNamespace(execute=lambda statement: executed.append(str(statement))))

    migration.upgrade()
    assert migration.revision == "0146"
    assert migration.down_revision == "0145"
    assert "ADD COLUMN IF NOT EXISTS user_id" in "\n".join(executed)

    executed.clear()
    migration.downgrade()
    assert "DROP COLUMN IF EXISTS user_id" in "\n".join(executed)


def test_gold_position_tenant_scope_migration_is_reversible(monkeypatch) -> None:
    path = Path(__file__).parents[2] / "migrations" / "versions" / "0188_gold_position_tenant_scope.py"
    spec = importlib.util.spec_from_file_location("migration_0188", path)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    executed: list[str] = []
    monkeypatch.setattr(migration, "op", SimpleNamespace(execute=lambda statement: executed.append(str(statement))))

    migration.upgrade()
    assert migration.revision == "0188_gold_position_tenant_scope"
    assert migration.down_revision == "0187_compare_result_tenant_scope"
    assert "ADD COLUMN IF NOT EXISTS tenant_id" in "\n".join(executed)

    executed.clear()
    migration.downgrade()
    assert "DROP COLUMN IF EXISTS tenant_id" in "\n".join(executed)


def test_gold_position_dependency_requires_trusted_tenant_context() -> None:
    from apps.api.dependencies import get_gold_position_service, get_tenant_context

    dependency = inspect.signature(get_gold_position_service).parameters["context"].default

    assert dependency.dependency is get_tenant_context
