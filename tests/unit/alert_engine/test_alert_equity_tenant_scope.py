from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from models.alert_engine import AlertEquityStateModel
from models.base import Base
from services.alert_engine.engine import AlertEngine


@pytest.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(
            lambda sync_conn: Base.metadata.create_all(
                sync_conn, tables=[AlertEquityStateModel.__table__]
            )
        )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as db:
        yield db
    await engine.dispose()


@pytest.mark.asyncio
async def test_alert_engine_equity_state_isolated_by_tenant(session) -> None:
    session.add_all([
        AlertEquityStateModel(
            tenant_id="tenant-a", user_id="same-user", book="actual",
            hwm_toman=100.0, hwm_flows_toman=0.0,
        ),
        AlertEquityStateModel(
            tenant_id="tenant-b", user_id="same-user", book="actual",
            hwm_toman=900.0, hwm_flows_toman=0.0,
        ),
    ])
    await session.flush()

    stmt = AlertEngine(session, tenant_id="tenant-a")._scope(
        select(AlertEquityStateModel).where(AlertEquityStateModel.user_id == "same-user"),
        AlertEquityStateModel,
    )
    rows = (await session.execute(stmt)).scalars().all()

    assert [(row.tenant_id, row.hwm_toman) for row in rows] == [("tenant-a", 100.0)]
