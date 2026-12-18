from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sqlalchemy import text

from core.database import close_database, init_database, session_scope


async def main() -> None:
    await init_database()
    try:
        async with session_scope() as session:
            print("select_1=", (await session.execute(text("SELECT 1"))).scalar_one())
            rows = (
                await session.execute(
                    text(
                        "SELECT c.relname, GREATEST(COALESCE(c.reltuples, 0), COALESCE(s.n_live_tup, 0))::bigint "
                        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "LEFT JOIN pg_stat_all_tables s ON s.relid = c.oid "
                        "WHERE n.nspname='public' AND c.relname IN "
                        "('brsapi_symbol_snapshots','daily_ohlcv','trade_ticks','funds')"
                    )
                )
            ).all()
            print("estimates=", rows)
            fund_rows = (
                await session.execute(
                    text(
                        "SELECT id, symbol, name, data_source, snapshot_date, updated_at "
                        "FROM funds WHERE snapshot_date IS NULL ORDER BY id"
                    )
                )
            ).mappings().all()
            print("funds_missing_snapshot_date=", json.dumps([dict(row) for row in fund_rows], ensure_ascii=True, default=str))
    finally:
        await close_database()


if __name__ == "__main__":
    asyncio.run(main())
