#!/usr/bin/env python
"""
Backfill Legacy Tables — پرکردن جداول قدیمی از جداول BrsApi
============================================================

Some legacy tables lost their writer when the old collector was retired.
Their BrsApi counterparts hold the same data with fresher dates, so this
script closes the gap (idempotent, safe to re-run):

  1. daily_real_legal  ← brsapi_historical_real_legal
     (join instruments.tsetmc_id = ins_id; PK (symbol_id, trade_date);
      trg_dual_dates stamps gregorian/shamsi automatically)
  2. codal_reports     ← services.codal_reports_bridge.sync_announcements_to_reports
  3. instruments       ← upsert from brsapi_symbol_snapshots
     (id/isin/tsetmc_id backfill so future joins keep working)

NOTE: legacy ``candlesticks`` and ``daily_history`` are VIEWs over
``brsapi_candlesticks`` / ``brsapi_historical_daily`` — they follow their
source tables automatically and need no backfill.

Usage:
    python scripts/backfill_legacy_tables.py              # all steps
    python scripts/backfill_legacy_tables.py --steps 1,2  # subset
"""
from __future__ import annotations

import argparse
import asyncio
import io
import sys
from datetime import date, timedelta
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

from logging import INFO, StreamHandler, getLogger

logger = getLogger("backfill_legacy")


async def connect_db():
    import asyncpg

    url = None
    with (_PROJECT_ROOT / ".env").open(encoding="utf-8", errors="replace") as env_file:
        for line in env_file:
            if line.startswith("DATABASE_URL="):
                url = line.split("=", 1)[1].strip().strip('"').strip("'")
                break
    url = url.replace("postgresql+asyncpg://", "postgresql://")
    return await asyncpg.connect(url, timeout=30)


# ── 1. daily_real_legal ──────────────────────────────────────────────────────
async def backfill_daily_real_legal(conn, days: int = 150) -> None:
    """Copy real/legal daily breakdown rows from the BrsApi table.

    The source's dual-date trigger only stamps gregorian_date for recent rows;
    older rows carry just the Jalali ``date`` string. So we build a
    jalali→gregorian mapping table for the window's distinct dates and do ONE
    big insert — two table scans total instead of one per day.

    FK is daily_real_legal_symbol_id_fkey → symbols(id bigint, name-keyed):
    the legacy universe is the `symbols` table (511 core symbols), so an
    inner join on the name is the only valid mapping.
    """
    import jdatetime

    start = date.today() - timedelta(days=days)
    start_jalali = jdatetime.date.fromgregorian(date=start).strftime("%Y-%m-%d")
    jalali_dates = await conn.fetch(
        "SELECT DISTINCT date j FROM brsapi_historical_real_legal "
        "WHERE date >= $1 AND date IS NOT NULL ORDER BY j", start_jalali)
    pairs = []
    for row in jalali_dates:
        try:
            y, m, d = (int(p) for p in row["j"].split("-"))
            pairs.append((row["j"], jdatetime.date(y, m, d).togregorian()))
        except Exception:
            continue
    logger.info("daily_real_legal: %d jalali dates in window since %s (%s)",
                len(pairs), start, start_jalali)
    if not pairs:
        return
    await conn.execute("DROP TABLE IF EXISTS tmp_jalali_map")
    await conn.execute(
        "CREATE TEMP TABLE tmp_jalali_map (jalali text PRIMARY KEY, greg date)")
    await conn.executemany(
        "INSERT INTO tmp_jalali_map (jalali, greg) VALUES ($1, $2)", pairs)

    n = await conn.fetchval("""
        INSERT INTO daily_real_legal
            (symbol_id, trade_date,
             real_buy_count, real_sell_count, legal_buy_count, legal_sell_count,
             real_buy_volume, real_sell_volume, legal_buy_volume, legal_sell_volume,
             real_buy_value, real_sell_value, legal_buy_value, legal_sell_value)
        SELECT s.id, t.greg,
               b.buy_real_count, b.sell_real_count, b.buy_legal_count, b.sell_legal_count,
               b.buy_real_volume, b.sell_real_volume, b.buy_legal_volume, b.sell_legal_volume,
               b.buy_real_value, b.sell_real_value, b.buy_legal_value, b.sell_legal_value
        FROM brsapi_historical_real_legal b
        JOIN tmp_jalali_map t ON t.jalali = b.date
        JOIN (SELECT DISTINCT ON (symbol) id, symbol FROM symbols
              ORDER BY symbol, updated_at DESC) s ON s.symbol = b.symbol
        ON CONFLICT (symbol_id, trade_date) DO NOTHING
        RETURNING 1
    """)
    # fetchval returns the first row only — count properly:
    total = await conn.fetchval("""
        SELECT count(*) FROM daily_real_legal
        WHERE trade_date IN (SELECT greg FROM tmp_jalali_map)
    """)
    await conn.execute("DROP TABLE IF EXISTS tmp_jalali_map")
    logger.info("daily_real_legal: inserted rows (last returned %s); table rows in window now %s",
                n, total)

    # Fix any dual-date NULLs the trigger missed
    rows = await conn.fetch(
        "SELECT symbol_id, trade_date FROM daily_real_legal "
        "WHERE gregorian_date IS NULL AND trade_date IS NOT NULL LIMIT 20000")
    if rows:
        import jdatetime
        for r in rows:
            jd = jdatetime.date.fromgregorian(date=r["trade_date"])
            await conn.execute(
                "UPDATE daily_real_legal SET gregorian_date=$2, shamsi_date=$3 "
                "WHERE symbol_id=$1 AND trade_date=$2",
                r["symbol_id"], r["trade_date"], jd.strftime("%Y-%m-%d"))
        logger.info("daily_real_legal: fixed %d dual-date NULLs", len(rows))


# ── 2. codal_reports ─────────────────────────────────────────────────────────
async def backfill_codal_reports() -> None:
    import core.database as db

    await db.init_database()
    assert db.async_session_factory is not None
    from services.codal_reports_bridge import sync_announcements_to_reports

    async with db.async_session_factory() as session:
        n = await sync_announcements_to_reports(session, days=10, limit=5000)
        await session.commit()
    logger.info("codal_reports: bridged %d announcements", n)


# ── 3. instruments ───────────────────────────────────────────────────────────
async def backfill_instruments(conn) -> None:
    """Upsert instruments from the freshest snapshots.

    instruments has PK(id=ins_id) plus UNIQUE(symbol) and UNIQUE(isin), and
    TSETMC alias twins share one ins_id across several symbol names — so:
    dedupe snapshots per ins_id (latest fetch wins), drop candidates whose
    symbol or isin is already owned by a different instruments row, then
    upsert on the PK.
    """
    n = await conn.fetchval("""
        WITH ins AS (
            INSERT INTO instruments (id, symbol, name, isin, status, shares_count,
                                     base_volume, eps, data_source, tsetmc_id, updated_at)
        SELECT s.ins_id, s.symbol, s.name, s.isin, 'active', s.shares_count,
               s.base_volume, s.eps, 'brsapi', s.ins_id, now()
        FROM (
            -- one symbol per ins_id, then one ins_id per symbol (alias twins)
            SELECT DISTINCT ON (symbol) t.*
            FROM (
                SELECT DISTINCT ON (ins_id) *
                FROM brsapi_symbol_snapshots
                WHERE ins_id IS NOT NULL AND isin IS NOT NULL
                  AND symbol IS NOT NULL AND symbol != ''
                  AND fetched_at >= date_trunc('day', now())
                ORDER BY ins_id, fetched_at DESC
            ) t
            ORDER BY symbol, COALESCE(t.trade_value, 0) DESC, t.fetched_at DESC
        ) s
        LEFT JOIN instruments osym ON osym.symbol = s.symbol AND osym.id != s.ins_id
        LEFT JOIN instruments oisin ON oisin.isin = s.isin AND oisin.id != s.ins_id
        WHERE osym.id IS NULL AND oisin.id IS NULL
        ON CONFLICT (id) DO UPDATE SET
            symbol = EXCLUDED.symbol,
            name = COALESCE(EXCLUDED.name, instruments.name),
            isin = EXCLUDED.isin,
            shares_count = COALESCE(EXCLUDED.shares_count, instruments.shares_count),
            base_volume = COALESCE(EXCLUDED.base_volume, instruments.base_volume),
            eps = COALESCE(EXCLUDED.eps, instruments.eps),
            tsetmc_id = EXCLUDED.tsetmc_id,
            updated_at = now()
            RETURNING 1
        ) SELECT count(*) FROM ins;
    """)
    missing_tsetmc = await conn.fetchval(
        "SELECT count(*) FROM instruments WHERE tsetmc_id IS NULL")
    logger.info("instruments: upserted %s rows; %s rows still without tsetmc_id", n, missing_tsetmc)


async def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill legacy tables from BrsApi tables")
    parser.add_argument("--steps", default="1,2,3", help="comma list: 1=real_legal, 2=codal, 3=instruments")
    parser.add_argument("--real-legal-days", type=int, default=150)
    args = parser.parse_args()
    steps = {s.strip() for s in args.steps.split(",")}

    root = getLogger()
    root.setLevel(INFO)
    root.addHandler(StreamHandler(sys.stdout))

    conn = await connect_db()
    try:
        if "1" in steps:
            await backfill_daily_real_legal(conn, args.real_legal_days)
        if "3" in steps:
            await backfill_instruments(conn)
    finally:
        await conn.close()

    if "2" in steps:
        await backfill_codal_reports()

    logger.info("✅ backfill done")


if __name__ == "__main__":
    asyncio.run(main())
