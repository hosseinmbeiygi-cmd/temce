from __future__ import annotations

import inspect

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from tabdeal.service import TabdealService


class _OrdersClient:
    async def get_open_orders(self, symbol=None):  # noqa: ANN001
        _ = symbol
        return [
            {
                "orderId": 101,
                "symbol": "BTCUSDT",
                "side": "BUY",
                "type": "LIMIT",
                "status": "FILLED",
                "price": "100",
                "origQty": "1",
                "executedQty": "1",
            }
        ]

    async def get_all_orders(self, symbol=None, limit=100):  # noqa: ANN001
        _ = symbol, limit
        return []


async def _session_for() -> tuple[object, AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.execute(text("""
            CREATE TABLE tabdeal_orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                instrument_id VARCHAR(50),
                owner_id VARCHAR(50), tenant_id VARCHAR(50), order_id BIGINT NOT NULL,
                client_order_id VARCHAR(100), symbol VARCHAR(20) NOT NULL,
                tabdeal_symbol VARCHAR(30), side VARCHAR(10) NOT NULL,
                type VARCHAR(20) NOT NULL, status VARCHAR(20) NOT NULL,
                price FLOAT, quantity FLOAT, executed_qty FLOAT,
                cumulative_quote_qty FLOAT, stop_price FLOAT,
                time_in_force VARCHAR(10), reduce_only BOOLEAN,
                is_working BOOLEAN, is_spot BOOLEAN, fee FLOAT,
                transact_time BIGINT, update_time BIGINT, raw_json TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """))
    return engine, AsyncSession(engine, expire_on_commit=False)


@pytest.mark.asyncio
async def test_tabdeal_orders_are_isolated_by_owner() -> None:
    engine, session = await _session_for()
    try:
        owner_a = TabdealService(session, _OrdersClient(), owner_id="user-a")
        await owner_a.sync_spot_orders()

        assert len(await owner_a.get_orders()) == 1

        owner_b = TabdealService(session, _OrdersClient(), owner_id="user-b")
        assert await owner_b.get_orders() == []
    finally:
        await session.close()
        await engine.dispose()


@pytest.mark.asyncio
async def test_tabdeal_orders_are_isolated_between_tenants_for_same_owner() -> None:
    engine, session = await _session_for()
    try:
        tenant_a = TabdealService(
            session, _OrdersClient(), owner_id="same-user", tenant_id="tenant-a"
        )
        tenant_b = TabdealService(
            session, _OrdersClient(), owner_id="same-user", tenant_id="tenant-b"
        )

        await tenant_a.sync_spot_orders()
        await tenant_b.sync_spot_orders()

        a_rows = await tenant_a.get_orders()
        b_rows = await tenant_b.get_orders()
        assert len(a_rows) == 1 and a_rows[0]["tenant_id"] == "tenant-a"
        assert len(b_rows) == 1 and b_rows[0]["tenant_id"] == "tenant-b"
    finally:
        await session.close()
        await engine.dispose()


def test_tabdeal_personal_models_have_nullable_tenant_scope() -> None:
    from tabdeal.models import (
        TabdealAccountModel,
        TabdealBalanceModel,
        TabdealListenKeyModel,
        TabdealOrderModel,
        TabdealTradeModel,
    )

    for model in (
        TabdealAccountModel,
        TabdealBalanceModel,
        TabdealListenKeyModel,
        TabdealOrderModel,
        TabdealTradeModel,
    ):
        assert model.__table__.c.tenant_id.nullable is True
        assert model.__table__.c.tenant_id.index is True


def test_tabdeal_tenant_migration_is_additive_and_reversible() -> None:
    from pathlib import Path

    path = Path(__file__).parents[3] / "migrations" / "versions" / "0192_tabdeal_tenant_scope.py"
    source = path.read_text(encoding="utf-8")
    assert 'revision = "0192_tabdeal_tenant_scope"' in source
    assert 'down_revision = "0191_ml_prediction_tenant_scope"' in source
    for table in (
        "tabdeal_orders",
        "tabdeal_trades",
        "tabdeal_accounts",
        "tabdeal_balances",
        "tabdeal_listen_keys",
    ):
        assert table in source
        assert "ADD COLUMN IF NOT EXISTS tenant_id" in source
        assert "ix_{table}_tenant_id" in source
    assert "DROP TABLE" not in source.upper()


def test_tabdeal_private_endpoints_require_authentication_and_tenant_context() -> None:
    from apps.api.dependencies import get_current_user, get_tenant_context
    from apps.api.endpoints import tabdeal

    for name in (
        "sync_tabdeal_orders",
        "sync_tabdeal_trades",
        "sync_tabdeal_account",
        "sync_tabdeal_fapi_orders",
        "get_tabdeal_orders",
        "get_tabdeal_trades",
        "get_tabdeal_account",
        "get_tabdeal_balances",
        "live_tabdeal_account",
        "live_tabdeal_open_orders",
        "live_tabdeal_my_trades",
        "live_tabdeal_fapi_positions",
        "live_tabdeal_fapi_account",
        "live_tabdeal_fapi_balance",
    ):
        parameters = inspect.signature(getattr(tabdeal, name)).parameters
        user_param = parameters["current_user"]
        context_param = parameters["context"]
        assert getattr(user_param.default, "dependency", None) is get_current_user
        assert getattr(context_param.default, "dependency", None) is get_tenant_context
