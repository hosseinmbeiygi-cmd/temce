from __future__ import annotations

import inspect
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


@pytest.mark.asyncio
async def test_db_backtest_repository_get_scopes_by_owner() -> None:
    from repositories.backtest_repository import _BacktestDbRepo

    result = MagicMock(scalar_one_or_none=MagicMock(return_value=None))
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)

    repo = _BacktestDbRepo(session, owner_id="user-a")
    await repo.get("bt-1")

    statement = session.execute.await_args.args[0]
    compiled = str(statement)
    assert "backtest_runs.created_by" in compiled
    assert "backtest_runs.id" in compiled


@pytest.mark.asyncio
async def test_db_backtest_repository_get_scopes_by_owner_and_tenant() -> None:
    """A shared user identity must not cross an active tenant boundary."""
    from repositories.backtest_repository import _BacktestDbRepo

    result = MagicMock(scalar_one_or_none=MagicMock(return_value=None))
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)

    repo = _BacktestDbRepo(session, owner_id="user-a", tenant_id="tenant-a")
    await repo.get("bt-1")

    statement = session.execute.await_args.args[0]
    compiled = str(statement)
    assert "backtest_runs.created_by" in compiled
    assert "backtest_runs.tenant_id" in compiled
    assert "backtest_runs.id" in compiled


def test_backtest_service_dependency_requires_trusted_tenant_context() -> None:
    """Unauthenticated tenant-less access must not reach backtest reads."""
    from apps.api.dependencies import get_backtest_service

    parameter = inspect.signature(get_backtest_service).parameters["context"]
    assert parameter.default is not inspect.Parameter.empty


def test_compare_history_scope_rejects_unassigned_legacy_tenant_rows() -> None:
    """Legacy NULL tenant rows must not be guessed into the active tenant."""
    from apps.api.endpoints.backtests import _compare_scope

    compiled = str(_compare_scope(user_id="same-user", tenant_id="tenant-a"))

    assert "compare_results.user_id" in compiled
    assert "compare_results.tenant_id" in compiled
    assert "IS NULL" not in compiled


@pytest.mark.asyncio
async def test_same_owner_runs_are_isolated_between_tenants() -> None:
    """The tenant predicate must affect returned rows, not only SQL text."""
    from models.backtest import BacktestRunModel
    from repositories.backtest_repository import _BacktestDbRepo

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(BacktestRunModel.__table__.create)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    async with factory() as session:
        session.add_all([
            BacktestRunModel(
                id="bt-tenant-a",
                name="A",
                strategy_type="s",
                created_by="same-user",
                tenant_id="tenant-a",
            ),
            BacktestRunModel(
                id="bt-tenant-b",
                name="B",
                strategy_type="s",
                created_by="same-user",
                tenant_id="tenant-b",
            ),
        ])
        await session.commit()

        result = await _BacktestDbRepo(
            session, owner_id="same-user", tenant_id="tenant-a"
        ).list()

    await engine.dispose()
    assert result.success
    assert [row.id for row in result.value.items] == ["bt-tenant-a"]
