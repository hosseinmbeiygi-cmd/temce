from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from models.portfolio import PortfolioModel, PortfolioPositionModel


def _load_migration():
    path = Path(__file__).parents[2] / "migrations" / "versions" / "0184_portfolio_tenant_scope.py"
    spec = importlib.util.spec_from_file_location("migration_0184", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_portfolio_tables_have_nullable_legacy_safe_tenant_scope() -> None:
    for model in (PortfolioModel, PortfolioPositionModel):
        column = model.__table__.c.tenant_id
        assert column.nullable is True
        assert column.index is True


def test_portfolio_tenant_migration_is_additive_and_legacy_safe() -> None:
    migration = _load_migration()
    executed: list[str] = []
    migration.op = SimpleNamespace(execute=lambda statement: executed.append(str(statement)))

    migration.upgrade()
    upgrade_sql = "\n".join(executed)
    assert migration.revision == "0184_portfolio_tenant_scope"
    assert migration.down_revision == "0183_generated_strategy_tenant_scope"
    assert upgrade_sql.count("ADD COLUMN IF NOT EXISTS tenant_id") == 2
    assert "DROP TABLE" not in upgrade_sql.upper()

    executed.clear()
    migration.downgrade()
    downgrade_sql = "\n".join(executed)
    assert "DROP COLUMN IF EXISTS tenant_id" in downgrade_sql


@pytest.mark.asyncio
async def test_portfolio_repository_applies_owner_and_tenant_scope() -> None:
    from repositories.portfolio_repository import PortfolioRepository

    row = SimpleNamespace(
        id="p-1", name="سبد", description=None, initial_capital=0,
        current_value=0, currency="IRR", owner="user-a", tenant_id="tenant-a",
    )
    session = MagicMock()
    session.execute = AsyncMock(
        side_effect=[
            SimpleNamespace(scalar_one_or_none=lambda: row),
            SimpleNamespace(scalar=lambda: 0),
            SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [])),
        ]
    )
    repo = PortfolioRepository(session)

    await repo.get_owned("p-1", owner_id="user-a", tenant_id="tenant-a")
    await repo.list_owned(owner_id="user-a", tenant_id="tenant-a")

    statements = [str(call.args[0]) for call in session.execute.await_args_list]
    assert all("portfolios.tenant_id" in statement for statement in statements)


@pytest.mark.asyncio
async def test_portfolio_service_persists_authenticated_tenant() -> None:
    from core.result import Result
    from services.portfolio_service import PortfolioService

    service = PortfolioService(session=None)  # type: ignore[arg-type]
    service.repo = MagicMock()
    service.repo.save = AsyncMock(return_value=Result.ok(SimpleNamespace()))

    await service.create_portfolio("سبد", owner_id="user-a", tenant_id="tenant-a")

    saved = service.repo.save.await_args.args[0]
    assert saved.owner_id == "user-a"
    assert saved.tenant_id == "tenant-a"


@pytest.mark.asyncio
async def test_admin_with_tenant_context_cannot_read_unscoped_portfolio() -> None:
    from core.result import Result
    from services.portfolio_service import PortfolioService

    service = PortfolioService(session=None)  # type: ignore[arg-type]
    service.repo = MagicMock()
    service.repo.get_owned = AsyncMock(return_value=Result.fail("not found"))

    await service.get_portfolio("p-1", owner_id=None, tenant_id="tenant-a")

    service.repo.get_owned.assert_awaited_once_with(
        "p-1", owner_id=None, tenant_id="tenant-a"
    )
    service.repo.get.assert_not_called()


@pytest.mark.asyncio
async def test_admin_list_with_tenant_context_cannot_list_unscoped_portfolios() -> None:
    from core.result import Result
    from services.portfolio_service import PortfolioService

    service = PortfolioService(session=None)  # type: ignore[arg-type]
    service.repo = MagicMock()
    service.repo.list_owned = AsyncMock(return_value=Result.ok(SimpleNamespace(items=[])))

    await service.list_portfolios(owner_id=None, tenant_id="tenant-a")

    service.repo.list_owned.assert_awaited_once_with(
        owner_id=None, tenant_id="tenant-a"
    )
    service.repo.list.assert_not_called()


@pytest.mark.asyncio
async def test_risk_service_adds_tenant_predicate_to_portfolio_query() -> None:
    from services.risk_metrics import PortfolioRiskService

    class _Result:
        def fetchall(self):
            return []

    class _Session:
        def __init__(self) -> None:
            self.statement = ""
            self.params = None

        async def execute(self, statement, params=None):
            self.statement = str(statement)
            self.params = params
            return _Result()

    session = _Session()
    service = PortfolioRiskService(session=session, tenant_id="tenant-a")  # type: ignore[arg-type]
    await service.portfolios("user-a")

    assert "tenant_id = :tenant_id" in session.statement
    assert session.params == {"owner": "user-a", "tenant_id": "tenant-a"}


@pytest.mark.asyncio
async def test_live_risk_monitor_never_uses_global_telegram_fallback(monkeypatch) -> None:
    from services.live_risk_monitor import LiveRiskMonitorService, RiskCheckResult

    captured: list[str] = []

    class _Sender:
        def __init__(self, *, chat_id: str = "", **_kwargs) -> None:
            captured.append(chat_id)

        async def send(self, _message: str):
            return SimpleNamespace(success=True)

    monkeypatch.setattr("integrations.notifications.TelegramSender", _Sender)
    service = LiveRiskMonitorService(session=MagicMock())
    await service._send_alerts([
        RiskCheckResult(rule="drawdown", triggered=True, details={}, owner_id=None),
    ])

    assert captured == []


@pytest.mark.asyncio
async def test_live_risk_monitor_scopes_scan_and_tags_results(monkeypatch) -> None:
    from core.result import Result
    from services.live_risk_monitor import LiveRiskMonitorService

    portfolio = SimpleNamespace(
        id="p-1", name="سبد", owner="user-a", tenant_id="tenant-a",
        initial_capital=100.0, current_value=100.0,
    )

    class _Result:
        def scalars(self):
            return SimpleNamespace(all=lambda: [portfolio])

    class _Session:
        def __init__(self) -> None:
            self.statement = ""

        async def execute(self, statement, params=None):
            self.statement = str(statement)
            return _Result()

    class _Repo:
        def __init__(self, _session):
            pass

        async def get_positions(self, _portfolio_id, **_kwargs):
            return Result.ok([{
                "symbol": "TEST", "avg_cost": 100.0, "current_price": 100.0,
                "weight_pct": 1.0, "unrealized_pnl": 0.0,
            }])

    monkeypatch.setattr("repositories.portfolio_repository.PortfolioRepository", _Repo)
    session = _Session()
    service = LiveRiskMonitorService(
        session=session, owner_id="user-a", tenant_id="tenant-a"
    )

    results = await service.check_all()

    assert "portfolios.owner" in session.statement
    assert "portfolios.tenant_id" in session.statement
    assert results
    assert all(result.owner_id == "user-a" for result in results)
    assert all(result.tenant_id == "tenant-a" for result in results)
