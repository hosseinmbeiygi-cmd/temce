"""Materialize verified TSETMC day bars without fetching or rewriting raw data."""
from __future__ import annotations

import gzip
import hashlib
import re
import sqlite3
from datetime import date
from decimal import Decimal
from pathlib import Path

from backfill_tsetmc_intraday_gaps import OUT, db_connect, prepare_ticks
from psycopg2.extras import execute_values

DDL = """
CREATE TABLE IF NOT EXISTS public.temce_offline_daily_bars (
    ins_code varchar(20) NOT NULL CHECK (ins_code ~ '^[1-9][0-9]{0,19}$'),
    symbol text NOT NULL CHECK (btrim(symbol) <> ''),
    issuer_name text,
    gregorian_date date NOT NULL,
    price_open numeric NOT NULL CHECK (price_open > 0),
    price_high numeric NOT NULL CHECK (price_high > 0),
    price_low numeric NOT NULL CHECK (price_low > 0),
    price_close numeric NOT NULL CHECK (price_close > 0),
    volume bigint NOT NULL CHECK (volume > 0),
    turnover numeric NOT NULL CHECK (turnover > 0),
    trade_count bigint NOT NULL CHECK (trade_count > 0),
    raw_sha256 char(64) NOT NULL,
    CHECK (price_low <= LEAST(price_open,price_close) AND GREATEST(price_open,price_close) <= price_high),
    PRIMARY KEY (ins_code,gregorian_date)
)
"""


def make_bar(d, i, symbol, issuer, count, volume, digest, blobs: Path):
    day = date.fromisoformat(d)
    if not re.fullmatch(r"[1-9][0-9]{0,19}", i) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("invalid verified instrument or SHA256")
    if not symbol.strip():
        raise ValueError("missing official symbol")
    path = blobs / day.isoformat() / f"{i}.{digest[:16]}.json.gz"
    with gzip.open(path, "rb") as f:
        raw = f.read(35_000_001)
    if len(raw) > 35_000_000 or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("raw SHA256 verification failed")
    ticks = prepare_ticks(raw, i, day, count, volume)
    for edge in (ticks[0], ticks[-1]):
        if any(t[:2] == edge[:2] and t[3] != edge[3] for t in ticks):
            raise ValueError("ambiguous opening or closing print")
    prices = [t[3] for t in ticks]
    turnover = sum((t[2] * t[3] for t in ticks), Decimal(0))
    return (i, symbol, issuer, day, prices[0], max(prices), min(prices), prices[-1],
            volume, turnover, count, digest)


def run() -> None:
    with sqlite3.connect((OUT / "state.sqlite").as_uri() + "?mode=ro", uri=True, timeout=5) as state:
        rows = state.execute("""
            SELECT j.d,j.i,o.symbol,o.issuer_name,j.count,j.volume,j.message
            FROM jobs j JOIN official_symbols o ON j.d=o.d AND j.i=o.i
            WHERE j.status='inserted' AND j.inserted=j.count
            ORDER BY j.d,j.i
        """).fetchall()
    bars, excluded = [], []
    for row in rows:
        try:
            bars.append(make_bar(*row, blobs=OUT/"raw"))
        except (ValueError, KeyError, TypeError, OSError) as exc:
            excluded.append((row[0], row[1], type(exc).__name__))
    if not bars:
        raise SystemExit(f"No verified bars available; {len(excluded)} excluded")
    with db_connect() as db, db.cursor() as c:
        c.execute("SET LOCAL statement_timeout = '30s'")
        c.execute(DDL)
        c.execute("CREATE INDEX IF NOT EXISTS ix_temce_offline_daily_bars_symbol_date "
                  "ON public.temce_offline_daily_bars(symbol,gregorian_date)")
        inserted = execute_values(c, """INSERT INTO public.temce_offline_daily_bars
                    (ins_code,symbol,issuer_name,gregorian_date,price_open,price_high,price_low,price_close,
                     volume,turnover,trade_count,raw_sha256) VALUES %s
                    ON CONFLICT(ins_code,gregorian_date) DO NOTHING RETURNING ins_code,gregorian_date""",
                bars, fetch=True)
        print(f"verified={len(bars)} inserted={len(inserted)} excluded={len(excluded)}",flush=True)
        for d, i, reason in excluded:
            print(f"excluded {d} {i} {reason}",flush=True)
        c.execute("""SELECT count(*),sum(trade_count),min(gregorian_date),max(gregorian_date)
                         FROM public.temce_offline_daily_bars""")
        print(c.fetchone(),flush=True)
    db.close()


if __name__ == "__main__":
    run()
