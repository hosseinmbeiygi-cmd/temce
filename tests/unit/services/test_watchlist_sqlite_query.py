"""SQLite compatibility regression for watchlist market-data enrichment."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from services.watchlist_service import WatchlistService


@pytest.mark.asyncio
async def test_watchlist_enrichment_uses_latest_snapshot_on_sqlite() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.execute(
            text(
                """
                CREATE TABLE brsapi_symbol_snapshots (
                    id INTEGER PRIMARY KEY,
                    ins_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    name TEXT,
                    price_last REAL,
                    price_last_change_pct REAL,
                    price_yesterday REAL,
                    trade_volume INTEGER,
                    trade_value REAL,
                    trade_count INTEGER,
                    eps REAL,
                    pe_ratio REAL,
                    sector TEXT,
                    buy_real_volume INTEGER,
                    buy_legal_volume INTEGER,
                    sell_real_volume INTEGER,
                    sell_legal_volume INTEGER,
                    time TEXT,
                    fetched_at TIMESTAMP
                )
                """
            )
        )
        await connection.execute(
            text(
                """
                CREATE TABLE brsapi_symbol_details (
                    ins_id TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    price_lowest_allowed REAL,
                    price_highest_allowed REAL,
                    free_float_pct REAL,
                    group_pe_ratio REAL,
                    ps_ratio REAL,
                    state TEXT
                )
                """
            )
        )
        now = datetime.now(UTC)
        await connection.execute(
            text(
                """
                INSERT INTO brsapi_symbol_snapshots
                (id, ins_id, symbol, name, price_last, fetched_at)
                VALUES
                (1, 'ins-1', 'فولاد', 'old', 100, :old_at),
                (2, 'ins-1', 'فولاد', 'new', 125, :new_at)
                """
            ),
            {"old_at": now - timedelta(minutes=2), "new_at": now},
        )
        await connection.execute(
            text(
                """
                INSERT INTO brsapi_symbol_details (ins_id, symbol, state)
                VALUES ('ins-1', 'فولاد', 'A')
                """
            )
        )

    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    async with factory() as session:
        result = await WatchlistService(session=session)._load_enriched_symbols_map()

    await engine.dispose()

    assert result["فولاد"]["name"] == "new"
    assert result["فولاد"]["price"] == 125
