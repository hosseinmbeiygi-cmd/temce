"""Contract tests for the chunked bulk upsert path.

The repository layer must write time-series data with one multi-row
``INSERT ... ON CONFLICT`` per chunk: no per-row SELECT, no duplicate keys,
last-write-wins de-duplication inside a batch, and no table-level locks.
These tests run on SQLite (the same portable SQL the repositories use) and
compile the PostgreSQL variant without a server.
"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table, UniqueConstraint, func, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from domain.market_data.quote import Quote
from domain.orderbook.entities import OrderBookSnapshot
from models.quote import QuoteModel
from models.trade import TradeModel
from repositories.bulk import BulkWriteResult, _chunk_size, bulk_upsert
from repositories.orderbook_repository import OrderBookRepository
from repositories.quote_repository import QuoteRepository
from repositories.trade_repository import Trade, TradeRepository


@pytest.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(QuoteModel.__table__.create)
        await conn.run_sync(TradeModel.__table__.create)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    async with factory() as db_session:
        yield db_session
    await engine.dispose()


def _quote(
    quote_id: str,
    price: float,
    *,
    date: str = "2026-11-30",
    created_at: datetime | None = None,
) -> Quote:
    return Quote(
        id=quote_id,
        instrument_id="i1",
        symbol="AAA",
        date=date,
        timeframe="1d",
        price_close=price,
        price_last=price,
        created_at=created_at,
    )


async def _count(session: AsyncSession, model) -> int:
    return (await session.execute(select(func.count()).select_from(model))).scalar_one()


async def test_bulk_save_inserts_once_then_updates_same_primary_keys(session: AsyncSession) -> None:
    repo = QuoteRepository(session)

    first = await repo.bulk_save([_quote(f"q{i}", 100.0 + i) for i in range(3)])
    assert first.success
    assert first.value == BulkWriteResult(attempted=3, written=3, chunks=1)
    await session.commit()
    before = dict((await session.execute(select(QuoteModel.id, QuoteModel.created_at))).all())

    second = await repo.bulk_save([_quote(f"q{i}", 200.0 + i) for i in range(3)])
    assert second.success
    assert second.value.written == 3
    await session.commit()

    assert await _count(session, QuoteModel) == 3
    prices = (await session.execute(select(QuoteModel.price_close).order_by(QuoteModel.id))).scalars().all()
    assert prices == [200.0, 201.0, 202.0]
    after = dict((await session.execute(select(QuoteModel.id, QuoteModel.created_at))).all())
    assert after == before, "an upsert must preserve the original ingestion timestamp"


async def test_bulk_save_splits_batches_into_chunks(session: AsyncSession) -> None:
    repo = QuoteRepository(session)

    result = await repo.bulk_save([_quote(f"c{i}", float(i)) for i in range(7)], batch_size=2)

    assert result.success
    assert result.value.chunks == 4
    assert await _count(session, QuoteModel) == 7


async def test_bulk_save_deduplicates_conflict_keys_keeping_last_row(session: AsyncSession) -> None:
    repo = QuoteRepository(session)

    result = await repo.bulk_save([_quote("dup", 1.0), _quote("dup", 2.0)])

    assert result.success
    assert result.value.attempted == 1
    assert result.value.deduplicated == 1
    assert await _count(session, QuoteModel) == 1
    price = (await session.execute(select(QuoteModel.price_close))).scalar_one()
    assert price == 2.0


async def test_on_conflict_nothing_is_idempotent(session: AsyncSession) -> None:
    repo = QuoteRepository(session)
    await repo.bulk_save([_quote("keep", 1.0)])
    await session.commit()

    result = await repo.bulk_save([_quote("keep", 99.0)], on_conflict="nothing")

    assert result.success
    assert await _count(session, QuoteModel) == 1
    price = (await session.execute(select(QuoteModel.price_close))).scalar_one()
    assert price == 1.0


async def test_empty_batch_is_a_noop(session: AsyncSession) -> None:
    result = await QuoteRepository(session).bulk_save([])

    assert result.success
    assert result.value == BulkWriteResult(attempted=0, written=0, chunks=0)


@pytest.fixture
def clean_memory_quote_repo():
    repo = QuoteRepository()
    repo._mem.clear()
    try:
        yield repo
    finally:
        repo._mem.clear()


async def test_in_memory_natural_key_upsert_replaces_same_daily_quote(
    clean_memory_quote_repo: QuoteRepository,
) -> None:
    repo = clean_memory_quote_repo
    first = _quote("old-id", 100.0)
    second = _quote("new-id", 125.0)

    first_result = await repo.bulk_save(
        [first],
        conflict_target=("symbol", "date", "timeframe"),
    )
    second_result = await repo.bulk_save(
        [second],
        conflict_target=("symbol", "date", "timeframe"),
    )

    assert first_result.success and second_result.success
    assert second_result.value.written == 1
    assert list(repo._mem._store) == ["new-id"]
    assert repo._mem._store["new-id"].price_close == 125.0


async def test_date_id_map_returns_newest_row_per_date(session: AsyncSession) -> None:
    repo = QuoteRepository(session)
    await repo.bulk_save(
        [
            _quote("old", 1.0, created_at=datetime(2026, 1, 1, 9, 0)),
            _quote("new", 2.0, created_at=datetime(2026, 2, 1, 9, 0)),
        ]
    )
    await session.commit()

    mapping = await repo.get_date_id_map("i1", ["2026-11-30", "2026-12-01"])

    assert mapping.success
    assert mapping.value == {"2026-11-30": "new"}


async def test_orderbook_bulk_save_in_memory_deduplicates_ids() -> None:
    repo = OrderBookRepository()
    newer = OrderBookSnapshot(
        id="ob1",
        instrument_id="i1",
        bids=[{"price": 100.0, "volume": 10}],
        asks=[{"price": 101.0, "volume": 12}],
    )
    older = OrderBookSnapshot(id="ob1", instrument_id="i1")

    result = await repo.bulk_save([older, newer])

    assert result.success
    assert result.value == BulkWriteResult(attempted=1, written=1, chunks=1, deduplicated=1)
    assert repo._mem._store["ob1"] is newer


async def test_composite_natural_key_upsert_and_server_default(session: AsyncSession) -> None:
    metadata = MetaData()
    table = Table(
        "bulk_probe",
        metadata,
        Column("instrument_id", String(20), primary_key=True),
        Column("ts", String(30), primary_key=True),
        Column("price", Integer),
        Column("created_at", String(40), server_default="db-default"),
        UniqueConstraint("instrument_id", "ts", name="uq_bulk_probe_key"),
    )
    assert session.bind is not None
    async with session.bind.begin() as conn:
        await conn.run_sync(metadata.create_all)

    rows = [
        {"instrument_id": "i1", "ts": "2026-11-30T09:00:00", "price": 10, "created_at": None},
        {"instrument_id": "i1", "ts": "2026-11-30T09:01:00", "price": 11, "created_at": None},
    ]
    first = await bulk_upsert(
        session, table, rows, conflict_target=["instrument_id", "ts"]
    )
    assert first.written == 2
    await session.commit()

    fresh = await bulk_upsert(
        session,
        table,
        [{"instrument_id": "i1", "ts": "2026-11-30T09:00:00", "price": 99, "created_at": None}],
        conflict_target=["instrument_id", "ts"],
    )
    assert fresh.written == 1
    await session.commit()

    stored = (await session.execute(select(table).order_by(table.c.ts))).mappings().all()
    assert [row["price"] for row in stored] == [99, 11]
    assert all(row["created_at"] == "db-default" for row in stored)


async def test_unknown_column_is_rejected_before_sql_runs(session: AsyncSession) -> None:
    with pytest.raises(ValueError, match="Unknown column"):
        await bulk_upsert(
            session,
            QuoteModel,
            [{"id": "q1", "not_a_column": 1}],
            conflict_target=["id"],
        )


async def test_update_without_conflict_target_is_rejected(session: AsyncSession) -> None:
    with pytest.raises(ValueError, match="conflict_target"):
        await bulk_upsert(session, QuoteModel, [{"id": "q1", "instrument_id": "i1"}])


def test_chunk_size_stays_below_driver_parameter_limits() -> None:
    # 25-column quote rows against asyncpg 32k bind parameters.
    assert _chunk_size(25, "postgresql", 10_000) == 1280
    # Legacy SQLite allows 999 variables per statement.
    assert _chunk_size(25, "sqlite", 10_000) == 39
    # The caller may request a smaller batch but never a larger one.
    assert _chunk_size(2, "postgresql", 10) == 10
    assert _chunk_size(2, "postgresql", None) == 1000


async def test_postgresql_statement_uses_on_conflict_and_no_table_lock() -> None:
    fake = MagicMock()
    fake.bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
    fake.execute = AsyncMock()
    rows = [
        {"id": "q1", "instrument_id": "i1", "symbol": "AAA", "date": "2026-11-30", "price_close": 1.0},
    ]

    await bulk_upsert(fake, QuoteModel, rows, conflict_target=["id"])

    statement = fake.execute.await_args.args[0]
    sql = str(statement.compile(dialect=postgresql.dialect())).upper()
    assert "ON CONFLICT (ID) DO UPDATE" in sql
    assert "PRICE_CLOSE" in sql
    assert "LOCK TABLE" not in sql


async def test_trade_repository_bulk_save_upserts_ticks(session: AsyncSession) -> None:
    repo = TradeRepository(session)
    ticks = [
        Trade(
            id=f"t{i}",
            instrument_id="i1",
            symbol="AAA",
            price=100.0 + i,
            volume=10,
            date="2026-11-30",
            time=f"09:{i:02d}:00",
        )
        for i in range(3)
    ]

    result = await repo.bulk_save(ticks)

    assert result.success
    assert result.value.written == 3
    assert await _count(session, TradeModel) == 3


def test_bulk_write_result_is_frozen() -> None:
    result = BulkWriteResult(attempted=1, written=1, chunks=1)
    with pytest.raises(AttributeError):
        result.written = 2  # type: ignore[misc]
