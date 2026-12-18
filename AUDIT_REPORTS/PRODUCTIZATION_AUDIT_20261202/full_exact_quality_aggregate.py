"""Read-only exact quality aggregates after table statistics are current."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sqlalchemy import text

from core.database import close_database, init_database, session_scope

QUERIES = {
    "brsapi_symbol_snapshots": """
      SELECT COUNT(*) AS rows,
        COUNT(*) FILTER (WHERE symbol IS NULL OR btrim(symbol)='') AS missing_symbol,
        COUNT(*) FILTER (WHERE gregorian_date IS NULL) AS missing_gregorian_date,
        COUNT(*) FILTER (WHERE fetched_at IS NULL) AS missing_fetched_at,
        COUNT(*) FILTER (WHERE price_last IS NULL) AS missing_price_last,
        COUNT(*) FILTER (WHERE price_last < 0 OR price_close < 0 OR price_first < 0 OR price_max < 0 OR price_min < 0) AS negative_price,
        COUNT(*) FILTER (WHERE price_last=0 OR price_close=0 OR price_first=0 OR price_max=0 OR price_min=0) AS zero_price,
        COUNT(*) FILTER (WHERE price_max IS NOT NULL AND price_min IS NOT NULL AND price_max > 0 AND price_min > 0 AND price_max < price_min) AS invalid_price_range,
        COUNT(*) FILTER (WHERE trade_volume < 0) AS negative_volume,
        COUNT(*) FILTER (WHERE trade_value < 0) AS negative_value,
        COUNT(*) FILTER (WHERE trade_count < 0) AS negative_trade_count
      FROM brsapi_symbol_snapshots
    """,
    "brsapi_historical_daily": """
      SELECT COUNT(*) AS rows,
        COUNT(*) FILTER (WHERE symbol IS NULL OR btrim(symbol)='') AS missing_symbol,
        COUNT(*) FILTER (WHERE gregorian_date IS NULL) AS missing_gregorian_date,
        COUNT(*) FILTER (WHERE date IS NULL OR btrim(date)='') AS missing_source_date,
        COUNT(*) FILTER (WHERE price_last < 0 OR price_close < 0 OR price_first < 0 OR price_max < 0 OR price_min < 0) AS negative_price,
        COUNT(*) FILTER (WHERE price_last=0 OR price_close=0) AS zero_price,
        COUNT(*) FILTER (WHERE price_max IS NOT NULL AND price_min IS NOT NULL AND price_max > 0 AND price_min > 0 AND price_max < price_min) AS invalid_price_range,
        COUNT(*) FILTER (WHERE trade_volume < 0) AS negative_volume,
        COUNT(*) FILTER (WHERE trade_value < 0) AS negative_value,
        COUNT(*) FILTER (WHERE trade_count < 0) AS negative_trade_count
      FROM brsapi_historical_daily
    """,
    "quotes": """
      SELECT COUNT(*) AS rows,
        COUNT(*) FILTER (WHERE symbol IS NULL OR btrim(symbol)='') AS missing_symbol,
        COUNT(*) FILTER (WHERE date IS NULL OR btrim(date)='') AS missing_date,
        COUNT(*) FILTER (WHERE timeframe IS NULL OR btrim(timeframe)='') AS missing_timeframe,
        COUNT(*) FILTER (WHERE price_last < 0 OR price_close < 0 OR price_open < 0 OR price_high < 0 OR price_low < 0 OR price_max < 0 OR price_min < 0) AS negative_price,
        COUNT(*) FILTER (WHERE price_last=0 OR price_close=0 OR price_open=0 OR price_high=0 OR price_low=0) AS zero_price,
        COUNT(*) FILTER (WHERE price_high IS NOT NULL AND price_low IS NOT NULL AND price_high > 0 AND price_low > 0 AND price_high < price_low) AS invalid_price_range,
        COUNT(*) FILTER (WHERE volume < 0) AS negative_volume,
        COUNT(*) FILTER (WHERE value < 0) AS negative_value,
        COUNT(*) FILTER (WHERE trade_count < 0) AS negative_trade_count
      FROM quotes
    """,
    "trades": """
      SELECT COUNT(*) AS rows,
        COUNT(*) FILTER (WHERE symbol IS NULL OR btrim(symbol)='') AS missing_symbol,
        COUNT(*) FILTER (WHERE date IS NULL OR btrim(date)='') AS missing_date,
        COUNT(*) FILTER (WHERE side IS NULL OR btrim(side)='') AS empty_side,
        COUNT(*) FILTER (WHERE price < 0) AS negative_price,
        COUNT(*) FILTER (WHERE price=0) AS zero_price,
        COUNT(*) FILTER (WHERE volume < 0) AS negative_volume,
        COUNT(*) FILTER (WHERE value < 0) AS negative_value
      FROM trades
    """,
    "brsapi_intraday_trades": """
      SELECT COUNT(*) AS rows,
        COUNT(*) FILTER (WHERE symbol IS NULL OR btrim(symbol)='') AS missing_symbol,
        COUNT(*) FILTER (WHERE gregorian_date IS NULL) AS missing_gregorian_date,
        COUNT(*) FILTER (WHERE trade_date IS NULL OR btrim(trade_date)='') AS missing_trade_date,
        COUNT(*) FILTER (WHERE price < 0) AS negative_price,
        COUNT(*) FILTER (WHERE price=0) AS zero_price,
        COUNT(*) FILTER (WHERE volume < 0) AS negative_volume
      FROM brsapi_intraday_trades
    """,
}


async def main() -> None:
    await init_database()
    try:
        report: dict[str, object] = {}
        async with session_scope(readonly=True) as session:
            await session.execute(text("SET LOCAL statement_timeout='600000ms'"))
            await session.execute(text("SET LOCAL max_parallel_workers_per_gather=4"))
            for table, query in QUERIES.items():
                print(f"audit_start={table}", flush=True)
                row = (await session.execute(text(query))).mappings().one()
                report[table] = dict(row)
                print(f"audit_done={table} rows={row['rows']}", flush=True)
                print(
                    "audit_row=" + json.dumps(dict(row), ensure_ascii=True, default=str),
                    flush=True,
                )
                await session.rollback()
        print(json.dumps(report, ensure_ascii=True, indent=2, default=str))
    finally:
        await close_database()


if __name__ == "__main__":
    asyncio.run(main())
