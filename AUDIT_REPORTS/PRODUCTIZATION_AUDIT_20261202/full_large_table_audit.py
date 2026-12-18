"""Exact, read-only batch audit for the large market-data tables.

The audit walks each primary-key index in bounded ranges.  It never loads the
whole table into Python and rolls back after every batch so a long read does
not retain one transaction snapshot for the entire run.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sqlalchemy import text

from core.database import close_database, init_database, session_scope

BATCH_SIZE = 100_000

TABLE_AUDITS: dict[str, tuple[str, ...]] = {
    "brsapi_symbol_snapshots": (
        "missing_symbol: symbol IS NULL OR btrim(symbol) = ''",
        "missing_gregorian_date: gregorian_date IS NULL",
        "missing_fetched_at: fetched_at IS NULL",
        "missing_price_last: price_last IS NULL",
        "negative_price: (price_last < 0 OR price_close < 0 OR price_first < 0 OR price_max < 0 OR price_min < 0)",
        "zero_price: (price_last = 0 OR price_close = 0 OR price_first = 0 OR price_max = 0 OR price_min = 0)",
        "invalid_price_range: price_max IS NOT NULL AND price_min IS NOT NULL AND price_max > 0 AND price_min > 0 AND price_max < price_min",
        "negative_volume: trade_volume < 0",
        "negative_value: trade_value < 0",
        "negative_trade_count: trade_count < 0",
    ),
    "quotes": (
        "missing_symbol: symbol IS NULL OR btrim(symbol) = ''",
        "missing_date: date IS NULL OR btrim(date) = ''",
        "missing_timeframe: timeframe IS NULL OR btrim(timeframe) = ''",
        "negative_price: (price_last < 0 OR price_close < 0 OR price_open < 0 OR price_high < 0 OR price_low < 0 OR price_max < 0 OR price_min < 0)",
        "zero_price: (price_last = 0 OR price_close = 0 OR price_open = 0 OR price_high = 0 OR price_low = 0)",
        "invalid_price_range: price_high IS NOT NULL AND price_low IS NOT NULL AND price_high > 0 AND price_low > 0 AND price_high < price_low",
        "negative_volume: volume < 0",
        "negative_value: value < 0",
        "negative_trade_count: trade_count < 0",
    ),
    "trades": (
        "missing_symbol: symbol IS NULL OR btrim(symbol) = ''",
        "missing_date: date IS NULL OR btrim(date) = ''",
        "empty_side: side IS NULL OR btrim(side) = ''",
        "negative_price: price < 0",
        "zero_price: price = 0",
        "negative_volume: volume < 0",
        "negative_value: value < 0",
    ),
}


def _condition_sql(condition: str) -> str:
    return condition.split(": ", 1)[1]


async def _next_ids(session: Any, table: str, last_id: object | None) -> list[object]:
    if last_id is None:
        stmt = text(f'SELECT id FROM "{table}" ORDER BY id LIMIT :limit')
        params = {"limit": BATCH_SIZE}
    else:
        stmt = text(f'SELECT id FROM "{table}" WHERE id > :last_id ORDER BY id LIMIT :limit')
        params = {"last_id": last_id, "limit": BATCH_SIZE}
    return list((await session.execute(stmt, params)).scalars().all())


async def _audit_table(session: Any, table: str, conditions: tuple[str, ...]) -> dict[str, Any]:
    counters = {condition.split(":", 1)[0]: 0 for condition in conditions}
    counters["rows"] = 0
    batches = 0
    last_id: object | None = None

    while True:
        ids = await _next_ids(session, table, last_id)
        if not ids:
            break
        upper_id = ids[-1]
        lower_clause = "" if last_id is None else "AND id > :last_id"
        count_expr = ["COUNT(*) AS rows"]
        count_expr.extend(
            f"COUNT(*) FILTER (WHERE {_condition_sql(condition)}) AS {condition.split(':', 1)[0]}"
            for condition in conditions
        )
        stmt = text(
            f'SELECT {", ".join(count_expr)} FROM "{table}" '
            f'WHERE id <= :upper_id {lower_clause}'
        )
        params: dict[str, object] = {"upper_id": upper_id}
        if last_id is not None:
            params["last_id"] = last_id
        result = (await session.execute(stmt, params)).mappings().one()
        counters["rows"] += int(result["rows"] or 0)
        for key in tuple(counters):
            if key != "rows":
                counters[key] += int(result[key] or 0)
        batches += 1
        last_id = upper_id
        await session.rollback()
        if batches % 10 == 0:
            print(f"{table}: batches={batches} rows={counters['rows']}", flush=True)

    counters["batches"] = batches
    return counters


async def main() -> None:
    await init_database()
    try:
        report: dict[str, Any] = {"batch_size": BATCH_SIZE, "tables": {}}
        async with session_scope(readonly=True) as session:
            for table, conditions in TABLE_AUDITS.items():
                report["tables"][table] = await _audit_table(session, table, conditions)
        print(json.dumps(report, ensure_ascii=True, indent=2))
    finally:
        await close_database()


if __name__ == "__main__":
    asyncio.run(main())
