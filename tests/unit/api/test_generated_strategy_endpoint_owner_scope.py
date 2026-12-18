from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest


class _SessionContext:
    def __init__(self) -> None:
        self.session = MagicMock()
        self.session.add = MagicMock()
        self.session.commit = AsyncMock()
        self.session.execute = AsyncMock()

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, exc_type, exc, tb):
        return False


@pytest.mark.asyncio
async def test_save_generated_strategies_persists_authenticated_owner(monkeypatch) -> None:
    from apps.api.endpoints import backtests
    from product_platform.tenancy.context import TenantContext

    context = _SessionContext()
    monkeypatch.setattr("core.database.async_session_factory", lambda: context)

    body = backtests.SaveStrategyRequest(
        strategies=[
            {
                "symbol": "فولاد",
                "strategy": "rsi",
                "metrics": {},
                "score": 1.0,
            }
        ],
        batch_name="private batch",
    )

    await backtests.save_strategies(
        body,
        user={"sub": "user-a", "tenant_id": "forged-claim", "roles": []},
        context=TenantContext("tenant-a", "user-a"),
    )

    saved_strategy = next(
        item for item in context.session.add.call_args_list
        if item.args and item.args[0].__class__.__name__ == "GeneratedStrategyModel"
    ).args[0]
    assert saved_strategy.user_id == "user-a"
    assert saved_strategy.tenant_id == "tenant-a"


@pytest.mark.asyncio
async def test_saved_generated_strategies_are_filtered_to_authenticated_owner(monkeypatch) -> None:
    from apps.api.endpoints import backtests
    from product_platform.tenancy.context import TenantContext

    context = _SessionContext()
    context.session.execute.return_value = SimpleNamespace(
        scalars=lambda: SimpleNamespace(all=lambda: [])
    )
    monkeypatch.setattr("core.database.async_session_factory", lambda: context)

    await backtests.get_saved_strategies(
        limit=50, user={"sub": "user-a", "roles": []}, context=TenantContext("tenant-a", "user-a")
    )

    statement = context.session.execute.await_args.args[0]
    assert "generated_strategies.user_id" in str(statement)
    assert "user-a" in statement.compile().params.values()


@pytest.mark.asyncio
async def test_saved_generated_strategies_are_filtered_to_authenticated_tenant(monkeypatch) -> None:
    from apps.api.endpoints import backtests
    from product_platform.tenancy.context import TenantContext

    context = _SessionContext()
    context.session.execute.return_value = SimpleNamespace(
        scalars=lambda: SimpleNamespace(all=lambda: [])
    )
    monkeypatch.setattr("core.database.async_session_factory", lambda: context)

    await backtests.get_saved_strategies(
        limit=50,
        user={"sub": "user-a", "tenant_id": "forged-claim", "roles": []},
        context=TenantContext("tenant-a", "user-a"),
    )

    statement = context.session.execute.await_args.args[0]
    assert "generated_strategies.tenant_id" in str(statement)
    assert "tenant-a" in statement.compile().params.values()


def test_strategy_generator_registry_isolated_by_owner(monkeypatch) -> None:
    from services import strategy_generator

    monkeypatch.setattr(strategy_generator, "_generators", {})

    first_a = strategy_generator.get_strategy_generator("user-a")
    second_a = strategy_generator.get_strategy_generator("user-a")
    first_b = strategy_generator.get_strategy_generator("user-b")

    assert first_a is second_a
    assert first_a is not first_b
    assert first_a.owner_id == "user-a"
    assert first_b.owner_id == "user-b"


def test_strategy_generator_registry_isolated_by_tenant(monkeypatch) -> None:
    from services import strategy_generator

    monkeypatch.setattr(strategy_generator, "_generators", {})

    tenant_a = strategy_generator.get_strategy_generator("user-a", tenant_id="tenant-a")
    tenant_b = strategy_generator.get_strategy_generator("user-a", tenant_id="tenant-b")

    assert tenant_a is not tenant_b


@pytest.mark.asyncio
async def test_generation_status_uses_authenticated_owner(monkeypatch) -> None:
    from apps.api.endpoints import backtests
    from product_platform.tenancy.context import TenantContext

    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(
        backtests,
        "get_strategy_generator",
        lambda owner_id, *, tenant_id: seen.append((owner_id, tenant_id))
        or SimpleNamespace(progress={"running": False}),
    )

    response = await backtests.generate_status(
        user={"sub": "user-a", "tenant_id": "forged-claim", "roles": []},
        context=TenantContext("tenant-a", "user-a"),
    )

    assert response.success is True
    assert seen == [("user-a", "tenant-a")]
