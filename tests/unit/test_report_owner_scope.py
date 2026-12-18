from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.result import Result


@pytest.mark.asyncio
async def test_backtest_report_repository_is_scoped_to_authenticated_owner(monkeypatch) -> None:
    from services import report_service as module

    seen: dict[str, str | None] = {}

    class _Repository:
        def __init__(self, session, owner_id=None, tenant_id=None):
            seen["owner_id"] = owner_id
            seen["tenant_id"] = tenant_id

        async def get(self, backtest_id):
            return Result.ok(
                SimpleNamespace(
                    id=backtest_id,
                    extra={},
                    strategy_name="demo",
                    initial_capital=100.0,
                    current_capital=101.0,
                    total_return_pct=1.0,
                    status="completed",
                    instrument_ids=["فولاد"],
                )
            )

    builder = MagicMock()
    builder.build = AsyncMock(return_value=Result.ok({"report": "ok"}))
    monkeypatch.setattr("repositories.backtest_repository.BacktestRepository", _Repository)

    service = module.ReportService(session=MagicMock(), owner_id="user-a", tenant_id="tenant-a")
    service._backtest_builder = builder
    result = await service.generate_backtest_report("run-b")

    assert result.success is True
    assert seen["owner_id"] == "user-a"
    assert seen["tenant_id"] == "tenant-a"


@pytest.mark.asyncio
async def test_portfolio_report_repository_is_scoped_to_owner_and_tenant(monkeypatch) -> None:
    from core import database
    from services import report_service as module

    seen: dict[str, str | None] = {}

    class _SessionContext:
        async def __aenter__(self):
            return MagicMock()

        async def __aexit__(self, *_args):
            return False

    class _Repository:
        def __init__(self, session):
            del session

        async def get_owned(self, portfolio_id, owner_id=None, tenant_id=None):
            seen.update(portfolio_id=portfolio_id, owner_id=owner_id, tenant_id=tenant_id)
            return Result.ok(SimpleNamespace(id=portfolio_id, name="private", positions=[]))

    monkeypatch.setattr(database, "async_session_factory", lambda: _SessionContext())
    monkeypatch.setattr("repositories.portfolio_repository.PortfolioRepository", _Repository)

    builder = MagicMock()
    builder.build = AsyncMock(return_value=Result.ok({"report": "ok"}))
    service = module.ReportService(
        session=MagicMock(), owner_id="user-a", tenant_id="tenant-a", portfolio_builder=builder
    )

    result = await service.generate_portfolio_report("portfolio-b")

    assert result.success is True
    assert seen == {
        "portfolio_id": "portfolio-b",
        "owner_id": "user-a",
        "tenant_id": "tenant-a",
    }


def test_report_dependency_derives_owner_from_current_user() -> None:
    from apps.api.dependencies import get_report_service

    service = get_report_service(
        session=MagicMock(),
        current_user={"sub": "user-a"},
        context=SimpleNamespace(tenant_id="tenant-a"),
    )

    assert service.owner_id == "user-a"
    assert service.tenant_id == "tenant-a"
