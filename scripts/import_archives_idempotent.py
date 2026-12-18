"""Import local archive JSON files into PostgreSQL without duplicate (symbol, date).

Covered archives
----------------
* history_data/*_history.json   -> brsapi_gold_coin_history / brsapi_gold_currency_pro_daily_history
* crypto_history/*_history.json -> brsapi_crypto_daily_history
* data/archive/precious_metals_forecasts.json -> archive_forecast_snapshots (created by this script)

The importer normalises dates (`1405/05/01` -> `1405-05-01`), deduplicates
inside the archive, and checks already-normalised keys in the database before
inserting. A database-level UNIQUE(symbol, date) constraint is used as a second
line of defence.

Usage:
    python scripts/import_archives_idempotent.py --dry-run
    python scripts/import_archives_idempotent.py
    python scripts/import_archives_idempotent.py --source history
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from scripts._db import database_url_async

HISTORY_DIR = PROJECT_ROOT / "history_data"
CRYPTO_DIR = PROJECT_ROOT / "crypto_history"
FORECAST_ARCHIVE = PROJECT_ROOT / "data" / "archive" / "precious_metals_forecasts.json"
FORECAST_TABLE = "archive_forecast_snapshots"

GOLD_TABLE = "brsapi_gold_coin_history"
CURRENCY_TABLE = "brsapi_gold_currency_pro_daily_history"
CRYPTO_TABLE = "brsapi_crypto_daily_history"

GOLD_SYMBOLS = {
    "IR_GOLD_18K", "IR_GOLD_24K", "IR_GOLD_MELTED",
    "IR_COIN_1G", "IR_COIN_BAHAR", "IR_COIN_EMAMI",
    "IR_COIN_HALF", "IR_COIN_QUARTER",
    "IR_PCOIN_1-1G", "IR_PCOIN_1-2G", "IR_PCOIN_1-3G", "IR_PCOIN_1-4G",
    "IR_PCOIN_1-5G", "IR_PCOIN_100MG", "IR_PCOIN_1G", "IR_PCOIN_200MG",
    "IR_PCOIN_300MG", "IR_PCOIN_400MG", "IR_PCOIN_500MG", "IR_PCOIN_600MG",
    "IR_PCOIN_700MG", "IR_PCOIN_800MG", "IR_PCOIN_900MG",
}

BATCH_SIZE = 5_000


def normalise_date(value: Any) -> str | None:
    """Return a canonical `YYYY-MM-DD` string for archive dates."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    raw = str(value).strip()
    if not raw:
        return None
    if "T" in raw:
        raw = raw.split("T", 1)[0]
    raw = raw.replace("/", "-").strip()
    match = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", raw)
    if match:
        return f"{match.group(1)}-{int(match.group(2)):02d}-{int(match.group(3)):02d}"
    return raw if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw) else None


def parse_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    cleaned = str(value).replace(",", "").replace("٬", "").strip()
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def is_gold_symbol(symbol: str) -> bool:
    return symbol in GOLD_SYMBOLS or symbol.startswith(("IR_GOLD_", "IR_COIN_", "IR_PCOIN_"))


def load_json(path: Path) -> Any:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def collect_price_rows(
    directory: Path,
    target_for_symbol,
    include_volume: bool,
    stats: dict[str, Any],
) -> dict[str, dict[tuple[str, str], dict[str, Any]]]:
    collected: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
    if not directory.exists():
        return collected

    for path in sorted(directory.glob("*_history.json")):
        stats["files_scanned"] += 1
        try:
            records = load_json(path)
        except (OSError, json.JSONDecodeError) as exc:
            stats["errors"].append(f"{path.name}: {type(exc).__name__}")
            continue
        if not isinstance(records, list):
            stats["errors"].append(f"{path.name}: expected JSON array")
            continue

        symbol = path.stem.replace("_history", "").strip().upper()
        if not symbol:
            continue
        table = target_for_symbol(symbol)
        bucket = collected.setdefault(table, {})

        for record in records:
            stats["records_scanned"] += 1
            if not isinstance(record, dict):
                stats["skipped_invalid"] += 1
                continue
            day = normalise_date(record.get("date"))
            close = parse_float(record.get("close"))
            if not day or close is None or close <= 0:
                stats["skipped_invalid"] += 1
                continue

            row = {
                "symbol": symbol,
                "date": day,
                "price_open": parse_float(record.get("open")),
                "price_high": parse_float(record.get("high")),
                "price_low": parse_float(record.get("low")),
                "price_close": close,
            }
            if include_volume:
                row["volume"] = parse_float(record.get("volume"))

            key = (symbol, day)
            if key in bucket:
                stats["skipped_duplicate_in_archive"] += 1
                continue
            bucket[key] = row
    return collected


def collect_forecast_rows(stats: dict[str, Any]) -> dict[str, dict[tuple[str, str], dict[str, Any]]]:
    if not FORECAST_ARCHIVE.exists():
        return {}
    stats["files_scanned"] += 1
    try:
        archive = load_json(FORECAST_ARCHIVE)
    except (OSError, json.JSONDecodeError) as exc:
        stats["errors"].append(f"{FORECAST_ARCHIVE.name}: {type(exc).__name__}")
        return {}

    snapshots = archive.get("snapshots") if isinstance(archive, dict) else None
    if not isinstance(snapshots, list):
        stats["errors"].append(f"{FORECAST_ARCHIVE.name}: missing snapshots")
        return {}

    bucket: dict[tuple[str, str], dict[str, Any]] = {}
    for snapshot in sorted(snapshots, key=lambda s: str(s.get("generated_at") or "")):
        day = normalise_date(snapshot.get("generated_at"))
        if not day:
            stats["skipped_invalid"] += 1
            continue
        assets = snapshot.get("assets") if isinstance(snapshot, dict) else None
        for symbol, asset in (assets or {}).items():
            stats["records_scanned"] += 1
            if not isinstance(asset, dict) or asset.get("status") != "generated":
                stats["skipped_invalid"] += 1
                continue
            key = (str(symbol).strip().upper(), day)
            payload = {
                "snapshot_id": snapshot.get("snapshot_id"),
                "generated_at": snapshot.get("generated_at"),
                "market": asset.get("market"),
                "display_name": asset.get("display_name"),
                "source": asset.get("source"),
                "current_price": asset.get("current_price"),
                "timeframes": asset.get("timeframes", []),
            }
            if key in bucket:
                stats["skipped_duplicate_in_archive"] += 1
                # Later snapshot wins for the same symbol/day.
            bucket[key] = {
                "symbol": key[0],
                "date": key[1],
                "snapshot_id": str(snapshot.get("snapshot_id") or ""),
                "market": str(asset.get("market") or ""),
                "payload": json.dumps(payload, ensure_ascii=False),
            }
    return {FORECAST_TABLE: bucket}


async def ensure_forecast_table(session: AsyncSession) -> None:
    await session.execute(text(f"""
        CREATE TABLE IF NOT EXISTS {FORECAST_TABLE} (
            id BIGSERIAL PRIMARY KEY,
            symbol VARCHAR(64) NOT NULL,
            date VARCHAR(20) NOT NULL,
            snapshot_id VARCHAR(64) NOT NULL,
            market VARCHAR(32),
            payload JSONB NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_{FORECAST_TABLE}_symbol_date UNIQUE (symbol, date)
        )
    """))
    await session.execute(text(f"""
        CREATE INDEX IF NOT EXISTS idx_{FORECAST_TABLE}_date ON {FORECAST_TABLE} (date)
    """))
    await session.commit()


async def existing_keys(session: AsyncSession, table: str) -> set[tuple[str, str]]:
    exists = await session.execute(
        text("SELECT 1 FROM information_schema.tables WHERE table_schema='public' AND table_name=:table"),
        {"table": table},
    )
    if exists.scalar() is None:
        return set()
    rows = (await session.execute(text(f"SELECT symbol, date FROM public.{table}"))).all()
    keys: set[tuple[str, str]] = set()
    for symbol, raw_date in rows:
        day = normalise_date(raw_date)
        if symbol and day:
            keys.add((str(symbol).strip().upper(), day))
    return keys


INSERT_SQL = {
    GOLD_TABLE: f"""
        INSERT INTO {GOLD_TABLE} (symbol, date, price_open, price_high, price_low, price_close)
        VALUES (:symbol, :date, :price_open, :price_high, :price_low, :price_close)
        ON CONFLICT (symbol, date) DO NOTHING
    """,
    CURRENCY_TABLE: f"""
        INSERT INTO {CURRENCY_TABLE} (symbol, date, price_open, price_high, price_low, price_close)
        VALUES (:symbol, :date, :price_open, :price_high, :price_low, :price_close)
        ON CONFLICT (symbol, date) DO NOTHING
    """,
    CRYPTO_TABLE: f"""
        INSERT INTO {CRYPTO_TABLE} (symbol, date, price_open, price_high, price_low, price_close, volume)
        VALUES (:symbol, :date, :price_open, :price_high, :price_low, :price_close, :volume)
        ON CONFLICT (symbol, date) DO NOTHING
    """,
    FORECAST_TABLE: f"""
        INSERT INTO {FORECAST_TABLE} (symbol, date, snapshot_id, market, payload)
        VALUES (:symbol, :date, :snapshot_id, :market, CAST(:payload AS JSONB))
        ON CONFLICT (symbol, date) DO NOTHING
    """,
}


async def insert_rows(
    session: AsyncSession,
    table: str,
    rows: dict[tuple[str, str], dict[str, Any]],
    existing: set[tuple[str, str]],
    dry_run: bool,
    stats: dict[str, Any],
) -> None:
    table_stats = stats["by_table"].setdefault(table, {"new": 0, "already_present": 0, "conflict": 0})
    pending = [row for key, row in rows.items() if key not in existing]
    table_stats["already_present"] += len(rows) - len(pending)

    if dry_run:
        table_stats["new"] += len(pending)
        return

    statement = text(INSERT_SQL[table])
    for offset in range(0, len(pending), BATCH_SIZE):
        for row in pending[offset:offset + BATCH_SIZE]:
            result = await session.execute(statement, row)
            if result.rowcount == 1:
                table_stats["new"] += 1
                existing.add((row["symbol"], row["date"]))
            else:
                table_stats["conflict"] += 1
        await session.commit()


async def run(args: argparse.Namespace) -> dict[str, Any]:
    started = time.monotonic()
    stats: dict[str, Any] = {
        "dry_run": args.dry_run,
        "sources": args.source,
        "files_scanned": 0,
        "records_scanned": 0,
        "skipped_invalid": 0,
        "skipped_duplicate_in_archive": 0,
        "errors": [],
        "by_table": {},
    }

    buckets: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
    if args.source in {"all", "history"}:
        for table, rows in collect_price_rows(
            HISTORY_DIR,
            lambda symbol: GOLD_TABLE if is_gold_symbol(symbol) else CURRENCY_TABLE,
            include_volume=False,
            stats=stats,
        ).items():
            target = buckets.setdefault(table, {})
            for key, row in rows.items():
                if key in target:
                    stats["skipped_duplicate_in_archive"] += 1
                target[key] = row
    if args.source in {"all", "crypto"}:
        for table, rows in collect_price_rows(
            CRYPTO_DIR, lambda symbol: CRYPTO_TABLE, include_volume=True, stats=stats
        ).items():
            target = buckets.setdefault(table, {})
            for key, row in rows.items():
                if key in target:
                    stats["skipped_duplicate_in_archive"] += 1
                target[key] = row
    if args.source in {"all", "forecast"}:
        for table, rows in collect_forecast_rows(stats).items():
            target = buckets.setdefault(table, {})
            for key, row in rows.items():
                if key in target:
                    stats["skipped_duplicate_in_archive"] += 1
                target[key] = row

    engine = create_async_engine(database_url_async(), pool_pre_ping=True)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            if not args.dry_run and FORECAST_TABLE in buckets:
                await ensure_forecast_table(session)
            for table in buckets:
                if table not in INSERT_SQL:
                    stats["errors"].append(f"unknown target table: {table}")
                    continue
                known = await existing_keys(session, table)
                await insert_rows(session, table, buckets[table], known, args.dry_run, stats)
    finally:
        await engine.dispose()

    stats["elapsed_seconds"] = round(time.monotonic() - started, 2)
    return stats


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="Only count rows; do not write to DB")
    parser.add_argument(
        "--source",
        choices=["all", "history", "crypto", "forecast"],
        default="all",
        help="Which archive family to import (default: all)",
    )
    return parser.parse_args()


def main() -> None:
    stats = asyncio.run(run(parse_args()))
    print(json.dumps(stats, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
