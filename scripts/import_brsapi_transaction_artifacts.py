"""Validate and insert raw BrsApi transaction artifacts idempotently.

The importer accepts only a transaction file whose active row count and volume
match the corresponding History.php day. Existing complete days are skipped;
partial days receive only their missing deterministic source keys.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import jdatetime
from psycopg2.extras import execute_values

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from brsapi.models.tsetmc import build_intraday_source_key
from brsapi.parsers.tsetmc import TsetmcParser
from scripts._db import psycopg2_connect
from scripts.download_brsapi_trade_days_background import _history_trade_totals

TABLE = "public.brsapi_intraday_trades"
COMMIT_BATCH_FILES = 100
IMPORT_ADVISORY_LOCK_KEY = 875_220_314


def validate_transaction_payload(
    payload: Any,
    *,
    expected: tuple[int, int],
) -> list[tuple[int, str, int, Decimal]]:
    """Normalize active transaction rows and enforce History totals."""
    records = TsetmcParser.parse_transactions(payload)
    rows: dict[int, tuple[int, str, int, Decimal]] = {}
    for record in records:
        if record.get("canceled"):
            continue
        row = int(record.get("row") or 0)
        time_text = str(record.get("time") or "")
        volume = int(record.get("volume") or 0)
        price = Decimal(str(record.get("price") or 0))
        if row <= 0 or volume <= 0 or not price.is_finite() or price <= 0:
            raise ValueError("unsafe transaction fields")
        if len(time_text) == 5:
            time_text = f"{time_text}:00"
        datetime.strptime(time_text, "%H:%M:%S")
        value = (row, time_text, volume, price)
        previous = rows.get(row)
        if previous is not None and previous != value:
            raise ValueError("conflicting transaction row")
        rows[row] = value
    normalized = sorted(rows.values(), key=lambda item: (item[1], item[0]))
    actual = (len(normalized), sum(item[2] for item in normalized))
    if actual != expected:
        raise ValueError(f"transaction totals mismatch: {actual[0]}/{expected[0]}, {actual[1]}/{expected[1]}")
    return normalized


def _history_expectations(path: Path, limit: int = 1000) -> dict[str, tuple[int, int]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return _history_trade_totals(payload, limit)


def _jalali_to_gregorian(value: str) -> date:
    year, month, day = (int(part) for part in value.split("-"))
    return jdatetime.date(year, month, day).togregorian()


def _existing_totals(conn, symbol: str, trade_date: str) -> tuple[int, int]:
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT count(*), coalesce(sum(volume),0) FROM {TABLE} WHERE symbol=%s AND trade_date=%s",
            (symbol, trade_date),
        )
        count, volume = cur.fetchone()
    return int(count), int(volume or 0)


def build_import_plan(
    expected_by_symbol: dict[str, dict[str, tuple[int, int]]],
    existing_by_symbol: dict[str, dict[str, tuple[int, int]]],
) -> list[tuple[str, str, tuple[int, int]]]:
    """Return only missing or partial days; complete days are never reloaded."""
    plan: list[tuple[str, str, tuple[int, int]]] = []
    for symbol in sorted(expected_by_symbol):
        existing = existing_by_symbol.get(symbol, {})
        for day, expected in sorted(expected_by_symbol[symbol].items(), reverse=True):
            if existing.get(day) != expected:
                plan.append((symbol, day, expected))
    return plan


def split_import_batches(items: list[Any], batch_size: int = COMMIT_BATCH_FILES):
    """Yield bounded batches so large imports use fewer database round trips."""
    if batch_size <= 0:
        raise ValueError("batch_size must be positive")
    for start in range(0, len(items), batch_size):
        yield items[start : start + batch_size]


def filter_requested_symbols(available: list[str], requested: list[str] | None) -> list[str]:
    """Return a deterministic symbol subset for parallel, non-overlapping workers."""
    if not requested:
        return sorted(available)
    wanted = set(requested)
    return sorted(symbol for symbol in available if symbol in wanted)


def filter_requested_days(paths: list[Path], requested_days: set[str] | None) -> list[Path]:
    """Return only completed day artifacts when a narrow import is requested."""
    if requested_days is None:
        return paths
    return [path for path in paths if path.stem in requested_days]


def advisory_lock_statement() -> str:
    """Serialize Timescale chunk writes across parallel import workers."""
    return "SELECT pg_advisory_xact_lock(%s)"


def _load_existing_totals(
    conn,
    symbols: list[str],
    *,
    enabled: bool = True,
) -> dict[str, dict[str, tuple[int, int]]]:
    """Load all symbol/day totals in one indexed query instead of one query/day."""
    totals: dict[str, dict[str, tuple[int, int]]] = {symbol: {} for symbol in symbols}
    if not symbols or not enabled:
        return totals
    with conn.cursor() as cur:
        cur.execute(f"SELECT EXISTS (SELECT 1 FROM {TABLE} LIMIT 1)")
        if not cur.fetchone()[0]:
            return totals
        cur.execute(
            f"SELECT symbol, trade_date, count(*), coalesce(sum(volume), 0) "
            f"FROM {TABLE} WHERE symbol = ANY(%s) GROUP BY symbol, trade_date",
            (symbols,),
        )
        for symbol, trade_date, count, volume in cur.fetchall():
            totals.setdefault(symbol, {})[str(trade_date)] = (int(count), int(volume or 0))
    return totals


def _instrument_ref(conn, symbol: str) -> str | None:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id FROM public.instruments WHERE symbol=%s LIMIT 1",
            (symbol,),
        )
        row = cur.fetchone()
        if row and row[0]:
            return str(row[0])
        cur.execute(
            "SELECT ins_id FROM public.brsapi_symbol_snapshots WHERE symbol=%s "
            "ORDER BY created_at DESC NULLS LAST LIMIT 1",
            (symbol,),
        )
        row = cur.fetchone()
        return str(row[0]) if row and row[0] else None


def import_run(
    run_dir: Path,
    report_path: Path,
    *,
    scan_existing: bool = True,
    requested_symbols: list[str] | None = None,
    requested_days: dict[str, set[str]] | None = None,
) -> dict[str, Any]:
    report_path.parent.mkdir(parents=True, exist_ok=True)
    summary: dict[str, int] = {"imported": 0, "already_complete": 0, "rejected": 0, "failed": 0}
    report: dict[str, Any] = {"run_dir": str(run_dir), "database_write": True, "symbols": {}}
    with psycopg2_connect(application_name="temce_import_brsapi_transactions") as conn:
        conn.autocommit = False
        expectations_by_symbol: dict[str, dict[str, tuple[int, int]]] = {}
        history_paths = sorted((run_dir / "history").glob("*.json"))
        selected = set(filter_requested_symbols([path.stem for path in history_paths], requested_symbols))
        for history_path in history_paths:
            symbol = history_path.stem
            if symbol not in selected:
                continue
            symbol_report = report["symbols"].setdefault(symbol, {"files": 0, "imported_rows": 0, "skipped": 0, "rejected": 0, "failed": 0})
            try:
                expectations_by_symbol[symbol] = _history_expectations(history_path)
            except Exception as exc:
                symbol_report.update({"failed": 1, "error": type(exc).__name__})
                summary["failed"] += 1
        existing_by_symbol = _load_existing_totals(
            conn,
            list(expectations_by_symbol),
            enabled=scan_existing,
        )
        for symbol, expectations in expectations_by_symbol.items():
            symbol_report = report["symbols"][symbol]
            ref = _instrument_ref(conn, symbol)
            raw_paths = filter_requested_days(
                sorted((run_dir / "raw_transactions" / symbol).glob("*.json")),
                None if requested_days is None else requested_days.get(symbol),
            )
            for raw_batch in split_import_batches(raw_paths):
                pending: list[tuple[list[tuple[Any, ...]], str, tuple[int, int], int]] = []
                for raw_path in raw_batch:
                    day = raw_path.stem
                    expected = expectations.get(day)
                    symbol_report["files"] += 1
                    if expected is None:
                        symbol_report["rejected"] += 1
                        summary["rejected"] += 1
                        continue
                    try:
                        payload = json.loads(raw_path.read_text(encoding="utf-8"))
                        rows = validate_transaction_payload(payload, expected=expected)
                        if existing_by_symbol.get(symbol, {}).get(day) == expected:
                            symbol_report["skipped"] += 1
                            summary["already_complete"] += 1
                            continue
                        gregorian = _jalali_to_gregorian(day)
                        values = [
                            (
                                symbol,
                                gregorian,
                                day,
                                day,
                                ref,
                                ref,
                                row,
                                time_text,
                                volume,
                                price,
                                False,
                                build_intraday_source_key(symbol=symbol, trade_date=day, row=row),
                            )
                            for row, time_text, volume, price in rows
                        ]
                        pending.append((values, day, expected, len(rows)))
                    except Exception as exc:
                        symbol_report["failed"] += 1
                        summary["failed"] += 1
                        symbol_report.setdefault("errors", []).append({"date": day, "error": type(exc).__name__, "reason": str(exc)[:300]})

                if not pending:
                    continue
                flattened = [row for values, _day, _expected, _count in pending for row in values]
                with conn.cursor() as cur:
                    cur.execute("SAVEPOINT import_batch")
                    cur.execute("SET LOCAL statement_timeout='90s'")
                    try:
                        cur.execute(advisory_lock_statement(), (IMPORT_ADVISORY_LOCK_KEY,))
                        execute_values(
                            cur,
                            f"INSERT INTO {TABLE} "
                            "(symbol,gregorian_date,trade_date,shamsi_date,ins_id,instrument_id,\"row\",time,volume,price,canceled,source_key) "
                            "VALUES %s ON CONFLICT (source_key,gregorian_date) DO NOTHING",
                            flattened,
                            page_size=10000,
                        )
                        cur.execute("RELEASE SAVEPOINT import_batch")
                    except Exception as exc:
                        cur.execute("ROLLBACK TO SAVEPOINT import_batch")
                        cur.execute("RELEASE SAVEPOINT import_batch")
                        for _values, day, _expected, _count in pending:
                            symbol_report["failed"] += 1
                            summary["failed"] += 1
                            symbol_report.setdefault("errors", []).append({"date": day, "error": type(exc).__name__, "reason": str(exc)[:300]})
                        conn.commit()
                        continue
                for _values, day, expected, count in pending:
                    existing_by_symbol.setdefault(symbol, {})[day] = expected
                    symbol_report["imported_rows"] += count
                    summary["imported"] += count
                conn.commit()
        conn.commit()
    report["summary"] = summary
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    parser.add_argument(
        "--skip-existing-scan",
        action="store_true",
        help="skip the expensive coverage scan and rely on idempotent conflict handling",
    )
    parser.add_argument("--symbol", action="append", dest="symbols", help="import only this symbol; repeat for workers")
    args = parser.parse_args()
    report_path = args.report or args.run_dir / "db_import_report.json"
    result = import_run(
        args.run_dir,
        report_path,
        scan_existing=not args.skip_existing_scan,
        requested_symbols=args.symbols,
    )
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0 if result["summary"]["failed"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
