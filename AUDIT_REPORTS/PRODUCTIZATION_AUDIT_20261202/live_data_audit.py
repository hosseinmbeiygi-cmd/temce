"""Read-only live PostgreSQL data-quality audit for TEMCE core data tables."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sqlalchemy import text

from core.database import close_database, init_database, session_scope

TABLES = (
    "brsapi_symbol_snapshots",
    "daily_ohlcv",
    "trade_ticks",
    "ingestion_market_snapshots",
    "orderbook_events",
    "symbols",
    "daily_history",
    "funds",
    "quotes",
    "trades",
)


async def _columns(session, table: str) -> set[str]:
    rows = (
        await session.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = :table"
            ),
            {"table": table},
        )
    ).scalars().all()
    return set(rows)


async def _estimate(session, table: str) -> int:
    value = (
        await session.execute(
            text(
                "SELECT GREATEST(COALESCE(c.reltuples, 0), COALESCE(s.n_live_tup, 0))::bigint "
                "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "LEFT JOIN pg_stat_all_tables s ON s.relid = c.oid "
                "WHERE n.nspname = 'public' AND c.relname = :table"
            ),
            {"table": table},
        )
    ).scalar_one_or_none()
    return int(value or 0)


async def _count(session, table: str, where: str = "TRUE", estimate: int | None = None) -> int | str:
    estimate = await _estimate(session, table) if estimate is None else estimate
    if 0 < estimate <= 1_000:
        return int((await session.execute(text(f'SELECT count(*) FROM "{table}" WHERE {where}'))).scalar_one())
    # Large or unanalyzed tables are deliberately not full-scanned by this
    # diagnostic. The report records the estimate and marks each quality check
    # unknown; a repair job must use a bounded/indexed query or an explicit
    # maintenance window.
    return "skipped_large_or_unanalyzed"


async def audit() -> dict[str, object]:
    report: dict[str, object] = {"generated_at": datetime.now(UTC).isoformat(), "tables": {}}
    async with session_scope() as session:
        tables: dict[str, object] = {}
        for table in TABLES:
            columns = await _columns(session, table)
            if not columns:
                tables[table] = {"exists": False}
                continue
            estimate = await _estimate(session, table)
            item: dict[str, object] = {
                "exists": True,
                "estimated_rows": estimate,
                "rows": await _count(session, table, estimate=estimate),
                "columns": sorted(columns),
            }
            if table == "daily_ohlcv":
                item["invalid_ohlc"] = await _count(
                    session,
                    table,
                    "open IS NOT NULL AND high IS NOT NULL AND low IS NOT NULL AND close IS NOT NULL "
                    "AND (open <= 0 OR high <= 0 OR low <= 0 OR close <= 0 OR high < low "
                    "OR high < GREATEST(open, close) OR low > LEAST(open, close))",
                    estimate,
                )
                item["missing_date"] = await _count(session, table, "trade_date IS NULL", estimate)
                item["missing_close"] = await _count(session, table, "close IS NULL OR close <= 0", estimate)
            elif table == "trade_ticks":
                item["invalid_price"] = await _count(session, table, "price IS NOT NULL AND price <= 0", estimate)
                item["negative_volume"] = await _count(session, table, "volume < 0", estimate)
                item["missing_trade_date"] = await _count(session, table, "trade_date IS NULL", estimate)
            elif table == "ingestion_market_snapshots":
                item["invalid_price"] = await _count(
                    session,
                    table,
                    "last_price IS NOT NULL AND last_price <= 0", estimate,
                )
                item["missing_fetched_at"] = await _count(session, table, "fetched_at IS NULL", estimate)
            elif table == "orderbook_events":
                item["invalid_side"] = await _count(session, table, "side NOT IN ('bid', 'ask')", estimate)
                item["negative_volume"] = await _count(session, table, "volume < 0", estimate)
                item["invalid_rank"] = await _count(session, table, "rank < 0", estimate)
            elif table == "funds":
                item["invalid_nav"] = await _count(session, table, "nav IS NOT NULL AND nav < 0", estimate)
                item["invalid_price"] = await _count(session, table, "price_last IS NOT NULL AND price_last <= 0", estimate)
                item["missing_snapshot_date"] = await _count(session, table, "snapshot_date IS NULL", estimate)
            elif table == "symbols":
                item["empty_symbol"] = await _count(session, table, "symbol IS NULL OR btrim(symbol) = ''", estimate)
            elif "fetched_at" in columns:
                item["missing_fetched_at"] = await _count(session, table, "fetched_at IS NULL", estimate)
            tables[table] = item
    report["tables"] = tables
    return report


async def main() -> None:
    await init_database()
    try:
        print(json.dumps(await audit(), ensure_ascii=False, indent=2, default=str))
    finally:
        await close_database()


if __name__ == "__main__":
    asyncio.run(main())
