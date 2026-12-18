"""Real PostgreSQL round-trip for the chunked bulk upsert path.

Runs only with ``-m needs_db`` (the default addopts exclude the marker). The
test creates a ``TEMP`` table on one connection, reflects it, writes through
``bulk_upsert`` and rolls the whole transaction back: no application table is
touched, and the engine uses ``NullPool`` so the temporary table dies with the
connection.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import MetaData, Table, func, select, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from core.config import settings
from repositories.bulk import bulk_upsert

pytestmark = pytest.mark.needs_db


@pytest.fixture
async def pg_connection() -> AsyncIterator[AsyncConnection]:
    url = settings.database_url_async
    if "postgresql" not in url:
        pytest.skip("PostgreSQL is required for this integration test")
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            try:
                yield connection
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()


async def _temp_table(connection: AsyncConnection) -> Table:
    name = f"bulk_probe_{uuid4().hex}"
    ddl = (
        f'CREATE TEMP TABLE "{name}" ('
        "instrument_id VARCHAR(20) NOT NULL, "
        "ts TIMESTAMPTZ NOT NULL, "
        "price DOUBLE PRECISION NOT NULL, "
        "created_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
        "PRIMARY KEY (instrument_id, ts)"
        ") ON COMMIT PRESERVE ROWS"
    )
    await connection.execute(text(ddl))
    return await connection.run_sync(
        lambda sync_connection: Table(name, MetaData(), autoload_with=sync_connection)
    )


async def test_bulk_upsert_round_trip_on_postgres(pg_connection: AsyncConnection) -> None:
    table = await _temp_table(pg_connection)
    start = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
    rows = [
        {
            "instrument_id": f"i{index % 5}",
            "ts": start + timedelta(seconds=index),
            "price": float(index),
        }
        for index in range(500)
    ]

    async with AsyncSession(bind=pg_connection, expire_on_commit=False) as session:
        first = await bulk_upsert(
            session,
            table,
            rows,
            conflict_target=["instrument_id", "ts"],
            batch_size=200,
        )
        assert first.attempted == 500
        assert first.written == 500
        assert first.chunks == 3
        assert first.deduplicated == 0

        before_rows = (
            await session.execute(
                select(table.c.instrument_id, table.c.ts, table.c.created_at)
            )
        ).all()
        before = {(row.instrument_id, row.ts): row.created_at for row in before_rows}

        updated_rows = [{**row, "price": 999.0} for row in rows]
        second = await bulk_upsert(
            session,
            table,
            updated_rows,
            conflict_target=["instrument_id", "ts"],
            batch_size=200,
        )
        assert second.written == 500

        count = (await session.execute(select(func.count()).select_from(table))).scalar_one()
        assert count == 500
        prices = (await session.execute(select(table.c.price))).scalars().all()
        assert set(prices) == {999.0}

        after_rows = (
            await session.execute(
                select(table.c.instrument_id, table.c.ts, table.c.created_at)
            )
        ).all()
        after = {(row.instrument_id, row.ts): row.created_at for row in after_rows}
        assert after == before, "upsert must preserve created_at on conflict"

        skipped = await bulk_upsert(
            session,
            table,
            [{**row, "price": -1.0} for row in rows],
            conflict_target=["instrument_id", "ts"],
            on_conflict="nothing",
        )
        assert skipped.written == 0
        prices = (await session.execute(select(table.c.price))).scalars().all()
        assert set(prices) == {999.0}
