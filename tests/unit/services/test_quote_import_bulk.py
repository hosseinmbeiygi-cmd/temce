"""CSV import must write one batch per file, not one SELECT+upsert per row."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from core.result import Result
from models.quote import QuoteModel
from repositories.quote_repository import QuoteRepository
from services.quote_import_service import QuoteImportService

CSV = (
    b"TICKER,DTYYYYMMDD,OPEN,HIGH,LOW,CLOSE,VOL\n"
    b"AAA,20261130,100,110,90,105,1000\n"
    b"AAA,20261130,100,111,91,106,1200\n"
)


class _FakeInstrumentRepo:
    def __init__(self, symbol: str = "AAA", instrument_id: str = "i1") -> None:
        self.symbol = symbol
        self.instrument_id = instrument_id

    async def get_by_symbol(self, symbol: str) -> Result[object]:
        if symbol != self.symbol:
            return Result.fail(f"unknown symbol {symbol}")
        return Result.ok(SimpleNamespace(id=self.instrument_id))


@pytest.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(QuoteModel.__table__.create)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    async with factory() as db_session:
        yield db_session
    await engine.dispose()


async def _count(session: AsyncSession) -> int:
    return (await session.execute(select(func.count()).select_from(QuoteModel))).scalar_one()


async def test_import_dedupes_dates_and_upserts_without_per_row_lookup(
    session: AsyncSession, monkeypatch
) -> None:
    repo = QuoteRepository(session)
    calls: list[int] = []
    original_bulk_save = repo.bulk_save

    async def spy_bulk_save(entities, **kwargs):
        calls.append(len(entities))
        return await original_bulk_save(entities, **kwargs)

    async def forbidden_get_by_date(*_args, **_kwargs):
        raise AssertionError("importer must not issue one query per row")

    monkeypatch.setattr(repo, "bulk_save", spy_bulk_save)
    monkeypatch.setattr(repo, "get_by_date", forbidden_get_by_date)
    service = QuoteImportService(repo, _FakeInstrumentRepo())  # type: ignore[arg-type]

    first = await service.import_from_bytes("AAA", CSV, filename="AAA.csv")

    assert first.success
    assert first.value["errors"] == []
    assert first.value["total_rows"] == 2
    assert first.value["imported"] == 1
    assert first.value["updated"] == 1
    assert calls == [1], "two rows with the same date must be one stored entity"
    assert await _count(session) == 1
    row = (await session.execute(select(QuoteModel))).scalar_one()
    assert row.price_close == 106.0
    assert row.volume == 1200

    second = await service.import_from_bytes("AAA", CSV, filename="AAA.csv")

    assert second.success
    assert second.value["imported"] == 0
    assert second.value["updated"] == 2
    assert calls == [1, 1]
    assert await _count(session) == 1
    row = (await session.execute(select(QuoteModel))).scalar_one()
    assert row.price_close == 106.0


async def test_import_unknown_symbol_does_not_write(
    session: AsyncSession, monkeypatch
) -> None:
    repo = QuoteRepository(session)
    service = QuoteImportService(repo, _FakeInstrumentRepo(symbol="OTHER"))  # type: ignore[arg-type]

    result = await service.import_from_bytes("AAA", CSV, filename="AAA.csv")

    assert result.success
    assert result.value["imported"] == 0
    assert result.value["updated"] == 0
    assert result.value["errors"], "the caller must see why nothing was written"
    assert await _count(session) == 0


async def test_import_bulk_failure_reports_zero_rows_written(
    session: AsyncSession, monkeypatch
) -> None:
    repo = QuoteRepository(session)

    async def failing_bulk_save(_entities, **_kwargs) -> Result[object]:
        return Result.fail("database unavailable")

    monkeypatch.setattr(repo, "bulk_save", failing_bulk_save)
    service = QuoteImportService(repo, _FakeInstrumentRepo())  # type: ignore[arg-type]

    result = await service.import_from_bytes("AAA", CSV, filename="AAA.csv")

    assert result.success
    assert result.value["imported"] == 0
    assert result.value["updated"] == 0
    assert any("bulk upsert failed" in error for error in result.value["errors"])
    assert await _count(session) == 0
