from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from core.time.market_dates import parse_market_date
from domain.market_data.quote import Quote
from models.quote import QuoteModel
from models.trade import TradeModel
from repositories.quote_repository import QuoteRepository
from repositories.trade_repository import Trade, TradeRepository


def test_parse_jalali_market_date_preserves_both_calendars() -> None:
    result = parse_market_date("1405-03-31")

    assert result.shamsi_date == "1405-03-31"
    assert result.gregorian_date == date(2026, 6, 21)


def test_parse_gregorian_compact_market_date_derives_jalali() -> None:
    result = parse_market_date("20261130")

    assert result.gregorian_date == date(2026, 11, 30)
    assert result.shamsi_date == "1405-09-09"


def test_market_date_provenance_columns_remain_optional_for_legacy_rows() -> None:
    assert QuoteModel.__table__.c.gregorian_date.nullable is True
    assert QuoteModel.__table__.c.shamsi_date.nullable is True


def test_parse_market_date_rejects_ambiguous_or_invalid_input() -> None:
    assert parse_market_date("") is None
    assert parse_market_date("not-a-date") is None


@pytest.mark.asyncio
async def test_quote_and_trade_models_preserve_date_provenance() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(QuoteModel.__table__.create)
        await connection.run_sync(TradeModel.__table__.create)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:  # type: AsyncSession
        quote = Quote(
            id="quote-date",
            instrument_id="instrument-1",
            symbol="AAA",
            date="1405-03-31",
            shamsi_date="1405-03-31",
            gregorian_date=date(2026, 6, 21),
            price_close=100,
            price_last=100,
        )
        trade = Trade(
            id="trade-date",
            instrument_id="instrument-1",
            symbol="AAA",
            date="1405-03-31",
            shamsi_date="1405-03-31",
            gregorian_date=date(2026, 6, 21),
            price=100,
        )
        assert (await QuoteRepository(session).save(quote)).success
        assert (await TradeRepository(session).save(trade)).success
        await session.commit()
        loaded_quote = (await QuoteRepository(session).get("quote-date")).value
        loaded_trade = (await TradeRepository(session).get("trade-date")).value

    assert loaded_quote is not None
    assert loaded_quote.gregorian_date == date(2026, 6, 21)
    assert loaded_quote.shamsi_date == "1405-03-31"
    assert loaded_trade is not None
    assert loaded_trade.gregorian_date == date(2026, 6, 21)
    assert loaded_trade.shamsi_date == "1405-03-31"
    await engine.dispose()
