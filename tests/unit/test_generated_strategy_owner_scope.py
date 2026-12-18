from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from models.generated_strategy import GeneratedStrategyModel


def _load_migration():
    path = Path(__file__).parents[2] / "migrations" / "versions" / "0147_generated_strategy_user_scope.py"
    spec = importlib.util.spec_from_file_location("migration_0147", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_generated_strategy_has_nullable_owner_for_legacy_rows() -> None:
    column = GeneratedStrategyModel.__table__.c.user_id

    assert column.nullable is True
    assert column.index is True


def test_generated_strategy_has_nullable_tenant_scope_for_legacy_rows() -> None:
    column = GeneratedStrategyModel.__table__.c.tenant_id

    assert column.nullable is True
    assert column.index is True


def test_generation_batch_has_nullable_tenant_scope_for_legacy_rows() -> None:
    from models.generated_strategy import GenerationBatchModel

    column = GenerationBatchModel.__table__.c.tenant_id

    assert column.nullable is True
    assert column.index is True


def test_generated_strategy_scope_migration_is_additive_and_reversible(monkeypatch) -> None:
    migration = _load_migration()
    executed: list[str] = []
    monkeypatch.setattr(migration, "op", SimpleNamespace(execute=lambda statement: executed.append(str(statement))))

    migration.upgrade()
    upgrade_sql = "\n".join(executed)
    assert migration.revision == "0147"
    assert migration.down_revision == "0146"
    assert "ADD COLUMN IF NOT EXISTS user_id" in upgrade_sql
    assert "ix_generated_strategies_user_id" in upgrade_sql
    assert "to_regclass" in upgrade_sql

    executed.clear()
    migration.downgrade()
    downgrade_sql = "\n".join(executed)
    assert "DROP INDEX IF EXISTS ix_generated_strategies_user_id" in downgrade_sql
    assert "DROP COLUMN IF EXISTS user_id" in downgrade_sql


@pytest.mark.asyncio
async def test_mass_scanner_persists_owner_and_indicator_strategy_type(monkeypatch) -> None:
    from services import mass_scanner_service as module

    class _SessionContext:
        def __init__(self) -> None:
            self.session = MagicMock()
            self.session.execute = AsyncMock()
            self.session.commit = AsyncMock()

        async def __aenter__(self):
            return self.session

        async def __aexit__(self, exc_type, exc, tb):
            return False

    context = _SessionContext()
    monkeypatch.setattr("core.database.async_session_factory", lambda: context)

    scanner = module.MassScannerService(owner_id="user-a", tenant_id="tenant-a")
    scanner._batch_id = "batch-1"
    scanner._results = [
        module.ScannerResult(
            symbol="فولاد",
            indicator_id="rsi",
            params={"period": 14},
            signal_config="oversold/overbought",
            metrics={"total_return_pct": 4.0},
            score=1.2,
        )
    ]

    await scanner._persist_results({})

    statement, params = context.session.execute.await_args.args
    sql = str(statement)
    assert ":user_id" in sql
    assert ":tenant_id" in sql
    assert "'indicator'" in sql
    assert params["user_id"] == "user-a"
    assert params["tenant_id"] == "tenant-a"


@pytest.mark.asyncio
async def test_generated_strategy_repository_persists_owner() -> None:
    from repositories.generated_strategy_repository import GeneratedStrategyRepository

    session = MagicMock()
    session.flush = AsyncMock()
    repo = GeneratedStrategyRepository(session)

    await repo.save({
        "id": "gs-1", "user_id": "user-a", "tenant_id": "tenant-a",
        "symbol": "فولاد", "score": 1.0,
    })

    saved = session.add.call_args.args[0]
    assert saved.user_id == "user-a"
    assert saved.tenant_id == "tenant-a"


@pytest.mark.asyncio
async def test_generated_strategy_repository_filters_reads_by_owner() -> None:
    from repositories.generated_strategy_repository import GeneratedStrategyRepository

    session = MagicMock()
    session.execute = AsyncMock(
        side_effect=[
            SimpleNamespace(scalar=lambda: 0),
            SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [])),
        ]
    )
    repo = GeneratedStrategyRepository(session)

    await repo.list_top(owner_id="user-a")

    statements = [str(call.args[0]) for call in session.execute.await_args_list]
    assert any("generated_strategies.user_id" in statement for statement in statements)


@pytest.mark.asyncio
async def test_generated_strategy_repository_filters_reads_by_tenant() -> None:
    from repositories.generated_strategy_repository import GeneratedStrategyRepository

    session = MagicMock()
    session.execute = AsyncMock(
        side_effect=[
            SimpleNamespace(scalar=lambda: 0),
            SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [])),
        ]
    )
    repo = GeneratedStrategyRepository(session)

    await repo.list_top(owner_id=None, tenant_id="tenant-a")

    statements = [str(call.args[0]) for call in session.execute.await_args_list]
    assert any("generated_strategies.tenant_id" in statement for statement in statements)


@pytest.mark.asyncio
async def test_saved_strategy_endpoint_filters_by_tenant(monkeypatch) -> None:
    from apps.api.endpoints.backtests import get_saved_strategies
    from product_platform.tenancy.context import TenantContext

    session = MagicMock()
    session.execute = AsyncMock(
        return_value=SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: []))
    )

    class _SessionContext:
        async def __aenter__(self):
            return session

        async def __aexit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr("core.database.async_session_factory", lambda: _SessionContext())
    response = await get_saved_strategies(
        limit=50,
        user={"sub": "user-a", "tenant_id": "forged-claim"},
        context=TenantContext("tenant-a", "user-a"),
    )

    assert response.success is True
    statement = session.execute.await_args.args[0]
    assert "generated_strategies.tenant_id" in str(statement)


def test_generated_strategy_tenant_migration_is_additive_and_legacy_safe() -> None:
    path = Path(__file__).parents[2] / "migrations" / "versions" / "0183_generated_strategy_tenant_scope.py"
    source = path.read_text(encoding="utf-8")

    assert 'revision = "0183_generated_strategy_tenant_scope"' in source
    assert 'down_revision = "0182_canonical_instrument_links_batch3"' in source
    assert '"generated_strategies"' in source
    assert '"generation_batches"' in source
    assert "ADD COLUMN IF NOT EXISTS tenant_id" in source
    assert "DROP TABLE" not in source.upper()


def test_compose_service_registry_isolated_by_owner(monkeypatch) -> None:
    from services import compose_service as module

    monkeypatch.setattr(module, "_compose_services", {})

    first_a = module.get_compose_service("user-a")
    second_a = module.get_compose_service("user-a")
    first_b = module.get_compose_service("user-b")

    assert first_a is second_a
    assert first_a is not first_b
    assert first_a.owner_id == "user-a"
    assert first_b.owner_id == "user-b"


def test_compose_service_registry_isolated_by_tenant(monkeypatch) -> None:
    from services import compose_service as module

    monkeypatch.setattr(module, "_compose_services", {})

    tenant_a = module.get_compose_service("user-a", tenant_id="tenant-a")
    tenant_b = module.get_compose_service("user-a", tenant_id="tenant-b")

    assert tenant_a is not tenant_b
    assert tenant_a.tenant_id == "tenant-a"
    assert tenant_b.tenant_id == "tenant-b"


@pytest.mark.asyncio
async def test_compose_status_resolves_authenticated_owner(monkeypatch) -> None:
    from apps.api.endpoints import compose as endpoint
    from product_platform.tenancy.context import TenantContext

    seen: list[tuple[str, str]] = []
    service = SimpleNamespace(progress={"running": False})

    def _get_service(owner_id: str, *, tenant_id: str):
        seen.append((owner_id, tenant_id))
        return service

    monkeypatch.setattr(endpoint, "get_compose_service", _get_service)

    response = await endpoint.compose_status(
        user={"sub": "user-a", "tenant_id": "forged-claim"},
        context=TenantContext("tenant-from-membership", "user-a"),
    )

    assert response.success is True
    assert seen == [("user-a", "tenant-from-membership")]


def test_mass_scanner_registry_isolated_by_owner(monkeypatch) -> None:
    from services import mass_scanner_service as module

    monkeypatch.setattr(module, "_scanner", None)
    monkeypatch.setattr(module, "_scanners", {})

    first_a = module.get_mass_scanner("user-a")
    second_a = module.get_mass_scanner("user-a")
    first_b = module.get_mass_scanner("user-b")

    assert first_a is second_a
    assert first_a is not first_b
    assert first_a._owner_id == "user-a"
    assert first_b._owner_id == "user-b"


@pytest.mark.asyncio
async def test_indicator_scan_results_filter_by_current_user(monkeypatch) -> None:
    from apps.api.endpoints.backtests import scan_indicators_results
    from product_platform.tenancy.context import TenantContext

    result = SimpleNamespace(fetchall=lambda: [])
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)

    await scan_indicators_results(
        session=session,
        user={"sub": "user-a", "tenant_id": "forged-claim"},
        context=TenantContext("tenant-a", "user-a"),
    )

    statement, params = session.execute.await_args.args
    sql = str(statement)
    assert "user_id = :user_id" in sql
    assert "tenant_id = :tenant_id" in sql
    assert params == {"user_id": "user-a", "tenant_id": "tenant-a"}


def test_mass_scanner_registry_isolated_by_tenant(monkeypatch) -> None:
    from services import mass_scanner_service as module

    monkeypatch.setattr(module, "_scanner", None)
    monkeypatch.setattr(module, "_scanners", {})

    first = module.get_mass_scanner("user-a", tenant_id="tenant-a")
    same = module.get_mass_scanner("user-a", tenant_id="tenant-a")
    other = module.get_mass_scanner("user-a", tenant_id="tenant-b")

    assert first is same
    assert first is not other
    assert other._tenant_id == "tenant-b"
