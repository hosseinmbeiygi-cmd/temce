"""Append-only gold/currency/crypto tables must return one row per symbol.

`sync_gold_currency` writes a new row per symbol on every cycle (the old
TRUNCATE was removed to stop deleting data). Without a latest-per-symbol
read, the API returns one row per historical cycle for the same symbol.
"""

from __future__ import annotations

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from brsapi.models.commodity import CommodityPriceModel, CurrencyPriceModel, GoldCoinPriceModel
from brsapi.models.crypto import CryptoPriceModel
from brsapi.services.query_service import BrsApiQueryService


@pytest.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        for model in (GoldCoinPriceModel, CurrencyPriceModel, CryptoPriceModel, CommodityPriceModel):
            await conn.run_sync(model.__table__.create)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    async with factory() as s:
        yield s
    await engine.dispose()


async def test_gold_prices_return_latest_per_symbol(session: AsyncSession) -> None:
    session.add_all(
        [
            GoldCoinPriceModel(id=1, symbol="X", price=100.0, fetched_at="2026-10-28T09:00:00.000Z"),
            GoldCoinPriceModel(id=2, symbol="X", price=110.0, fetched_at="2026-10-28T09:05:00.000Z"),
            # Late backfill: inserted last, but its source time is older.
            GoldCoinPriceModel(id=3, symbol="X", price=90.0, fetched_at="2026-10-28T08:00:00.000Z"),
            GoldCoinPriceModel(id=4, symbol="Y", price=200.0, fetched_at="2026-10-28T09:00:00.000Z"),
        ]
    )
    await session.commit()

    rows = await BrsApiQueryService(session).get_gold_coin_prices()

    by_symbol = {row["symbol"]: row for row in rows}
    assert len(rows) == 2
    assert by_symbol["X"]["price"] == 110.0
    assert by_symbol["X"]["id"] == 2
    assert by_symbol["Y"]["price"] == 200.0


async def test_currency_prices_return_latest_per_symbol(session: AsyncSession) -> None:
    session.add_all(
        [
            CurrencyPriceModel(id=1, symbol="USD", price=60000.0, fetched_at="2026-10-28T09:00:00.000Z"),
            CurrencyPriceModel(id=2, symbol="USD", price=61000.0, fetched_at="2026-10-28T09:05:00.000Z"),
            CurrencyPriceModel(id=3, symbol="USD", price=59000.0, fetched_at="2026-10-28T08:00:00.000Z"),
        ]
    )
    await session.commit()

    rows = await BrsApiQueryService(session).get_currency_prices()

    assert len(rows) == 1
    assert rows[0]["price"] == 61000.0


async def test_crypto_prices_are_deduped_then_sorted(session: AsyncSession) -> None:
    session.add_all(
        [
            CryptoPriceModel(id=1, name="Bitcoin", symbol="BTC", rank=2, price_usd=100.0, fetched_at="2026-10-28T09:00:00.000Z"),
            CryptoPriceModel(id=2, name="Bitcoin", symbol="BTC", rank=2, price_usd=110.0, fetched_at="2026-10-28T09:05:00.000Z"),
            CryptoPriceModel(id=3, name="Ethereum", symbol="ETH", rank=1, price_usd=50.0, fetched_at="2026-10-28T09:00:00.000Z"),
            # Late backfill for BTC must not win.
            CryptoPriceModel(id=4, name="Bitcoin", symbol="BTC", rank=2, price_usd=90.0, fetched_at="2026-10-28T08:00:00.000Z"),
        ]
    )
    await session.commit()

    rows = await BrsApiQueryService(session).get_crypto_prices(limit=50)

    assert [row["symbol"] for row in rows] == ["ETH", "BTC"]
    btc = next(row for row in rows if row["symbol"] == "BTC")
    assert btc["price_usd"] == 110.0
    assert btc["id"] == 2


async def test_latest_commodities_only_load_requested_rows(session: AsyncSession) -> None:
    session.add_all([
        CommodityPriceModel(id=1, symbol="A", category="metal", time_unix=4),
        CommodityPriceModel(id=2, symbol="A", category="metal", time_unix=1),
        CommodityPriceModel(id=3, symbol="A", category="metal", time_unix=4),
        CommodityPriceModel(id=4, symbol="A", category="energy", time_unix=5),
        CommodityPriceModel(id=5, symbol="B", category="metal", time_unix=None),
    ])
    await session.commit()
    session.expunge_all()
    loaded = []
    event.listen(session.sync_session, "loaded_as_persistent", lambda _, obj: loaded.append(obj.id))
    rows = await BrsApiQueryService(session).get_commodity_prices(category="metal", latest_only=True, limit=1)
    assert [row["id"] for row in rows] == [3]
    assert loaded == [3]

    history = await BrsApiQueryService(session).get_commodity_prices(limit=2)
    assert [row["time_unix"] for row in history] == [5, 4]


async def test_crypto_timestamp_ties_and_missing_times(session: AsyncSession) -> None:
    for key, symbol, timestamp in [
        (1, "A", "2026-05"),
        (2, "A", "2026-05"),
        (3, "A", None),
        (4, "B", None),
        (5, "B", None),
    ]:
        session.add(CryptoPriceModel(id=key, symbol=symbol, name=symbol, fetched_at=timestamp))
    await session.commit()
    rows = await BrsApiQueryService(session).get_crypto_prices(sort_by="name")
    assert [row["id"] for row in rows] == [2, 5]
