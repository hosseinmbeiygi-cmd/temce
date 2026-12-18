from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from models.alert_engine import AlertMonitorModel, AlertNotificationModel
from models.base import Base
from services.alert_engine.engine import AlertEngine


@pytest.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(
            lambda sync_conn: Base.metadata.create_all(
                sync_conn, tables=[AlertMonitorModel.__table__, AlertNotificationModel.__table__]
            )
        )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as db:
        yield db
    await engine.dispose()


@pytest.mark.asyncio
async def test_alert_engine_lists_only_the_active_tenant_rows(session) -> None:
    session.add_all([
        AlertMonitorModel(id="mon-a", user_id="same-user", tenant_id="tenant-a", symbol="AAA"),
        AlertMonitorModel(id="mon-b", user_id="same-user", tenant_id="tenant-b", symbol="BBB"),
    ])
    await session.flush()

    items = await AlertEngine(session, tenant_id="tenant-a").list_monitors("same-user")

    assert [item["symbol"] for item in items] == ["AAA"]


@pytest.mark.asyncio
async def test_alert_engine_notifications_are_tenant_scoped(session) -> None:
    session.add_all([
        AlertNotificationModel(
            id="ntf-a", user_id="same-user", tenant_id="tenant-a", severity="info",
            event_type="x", title="A", dedupe_key="a"
        ),
        AlertNotificationModel(
            id="ntf-b", user_id="same-user", tenant_id="tenant-b", severity="info",
            event_type="x", title="B", dedupe_key="b"
        ),
    ])
    await session.flush()

    items = await AlertEngine(session, tenant_id="tenant-a").list_notifications("same-user")

    assert [item["id"] for item in items] == ["ntf-a"]
