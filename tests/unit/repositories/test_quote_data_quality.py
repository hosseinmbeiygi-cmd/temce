"""Quote repository rejects rows that cannot be used as market data."""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from domain.market_data.quote import Quote
from models.quote import QuoteModel
from repositories.quote_repository import QuoteRepository


@pytest.fixture
async def session() -> AsyncSession:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(QuoteModel.__table__.create)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    async with factory() as db_session:
        yield db_session
    await engine.dispose()


def _quote(**overrides: object) -> Quote:
    values: dict[str, object] = {
        "id": "q-quality",
        "instrument_id": "instrument-1",
        "symbol": "AAA",
        "date": "1405-09-12",
        "timeframe": "1d",
        "price_close": 100.0,
        "price_last": 100.0,
        "price_open": 0.0,
        "price_high": 0.0,
        "price_low": 0.0,
    }
    values.update(overrides)
    return Quote(**values)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_bulk_save_rejects_quote_without_identity_or_price(session: AsyncSession) -> None:
    result = await QuoteRepository(session).bulk_save(
        [_quote(symbol="", date="", price_close=0.0, price_last=0.0)]
    )

    assert not result.success
    assert "invalid_quote" in (result.error or "")
    assert (await session.execute(select(QuoteModel))).scalars().all() == []


@pytest.mark.asyncio
async def test_bulk_save_allows_legacy_zero_optional_ohlc_fields(session: AsyncSession) -> None:
    result = await QuoteRepository(session).bulk_save([_quote()])

    assert result.success
    row = (await session.execute(select(QuoteModel))).scalar_one()
    assert row.symbol == "AAA"
    assert row.price_close == 100.0
    assert row.price_open is None
