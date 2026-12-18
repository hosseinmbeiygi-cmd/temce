"""Database-backed owner isolation for the private paper-trading journal.

The fixture uses an in-memory SQLite database and creates only the two tables
needed by this service. It never connects to the application's PostgreSQL
database and does not exercise migrations or external providers.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from models.paper_trading import PaperSignalSnapshotModel, PaperTradeModel
from services.paper_trading_service import PaperTradingService

pytestmark = pytest.mark.integration


def _snapshot(
    snapshot_id: str,
    user_id: str | None,
    symbol: str,
    tenant_id: str | None = None,
) -> PaperSignalSnapshotModel:
    return PaperSignalSnapshotModel(
        id=snapshot_id,
        batch_id=f"batch-{snapshot_id}",
        generated_at=datetime(2026, 12, 5, 9, 0),
        user_id=user_id,
        tenant_id=tenant_id,
        symbol=symbol,
        name=symbol,
        market="stock",
        direction="buy",
        timeframe="daily",
        source="test",
        price=100.0,
        stop_loss="95",
        targets="110, 120",
        reason="isolated test signal",
    )


@pytest.mark.asyncio
async def test_private_signal_journal_and_trade_open_are_owner_scoped() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async_session = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(PaperSignalSnapshotModel.__table__.create)
            await connection.run_sync(PaperTradeModel.__table__.create)

        async with async_session() as session:
            session.add_all(
                [
                    _snapshot("public", None, "PUBLIC"),
                    _snapshot("owner-a", "user-a", "A"),
                    _snapshot("owner-b", "user-b", "B"),
                ]
            )
            await session.commit()

            user_a = PaperTradingService(session)
            user_b = PaperTradingService(session)

            a_rows = await user_a.list_snapshots(user_id="user-a")
            b_rows = await user_b.list_snapshots(user_id="user-b")

            assert {row["id"] for row in a_rows.value.items} == {"public", "owner-a"}
            assert {row["id"] for row in b_rows.value.items} == {"public", "owner-b"}

            denied = await user_a.open_trade("owner-b", user_id="user-a")
            assert denied.success is False
            assert "not found" in (denied.error or "").lower()

            opened = await user_a.open_trade("owner-a", user_id="user-a")
            assert opened.success is True

            trades = (await session.execute(select(PaperTradeModel))).scalars().all()
            assert len(trades) == 1
            assert trades[0].signal_snapshot_id == "owner-a"
            assert trades[0].user_id == "user-a"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_same_user_data_isolated_between_tenants() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async_session = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(PaperSignalSnapshotModel.__table__.create)
            await connection.run_sync(PaperTradeModel.__table__.create)

        async with async_session() as session:
            session.add_all(
                [
                    _snapshot("tenant-a", "same-user", "A", "tenant-a"),
                    _snapshot("tenant-b", "same-user", "B", "tenant-b"),
                ]
            )
            await session.commit()

            tenant_a = PaperTradingService(session, tenant_id="tenant-a")
            tenant_b = PaperTradingService(session, tenant_id="tenant-b")

            a_rows = await tenant_a.list_snapshots(user_id="same-user")
            b_rows = await tenant_b.list_snapshots(user_id="same-user")

            assert {row["id"] for row in a_rows.value.items} == {"tenant-a"}
            assert {row["id"] for row in b_rows.value.items} == {"tenant-b"}

            denied = await tenant_a.open_trade("tenant-b", user_id="same-user")
            assert denied.success is False
            assert "not found" in (denied.error or "").lower()
    finally:
        await engine.dispose()
