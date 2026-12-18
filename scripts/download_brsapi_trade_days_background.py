"""Background raw downloader for selected TSETMC transaction days.

Workflow per symbol:
1. Read the existing database transaction dates and local archive inventory.
2. Fetch/cache one History.php payload (no retries).
3. Select only history rows with both trade count and volume greater than zero.
4. Fetch Transaction.php only for dates not already present in the database or
   raw output directory.

The default mode imports each completed day immediately. ``--import-at-end``
keeps all downloaded transaction days for one symbol in the raw archive and
starts the idempotent database import only after that symbol's download phase
has finished.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from brsapi.budget import get_budget_governor
from brsapi.client import BrsApiClient, BrsApiEndpoints
from brsapi.config import settings as brsapi_settings
from brsapi.parsers.tsetmc import TsetmcParser
from scripts._db import psycopg2_connect

TEHRAN = ZoneInfo("Asia/Tehran")
AUTOMOTIVE_SYMBOLS = ("خودرو", "خساپا", "خپارس", "خبهمن", "خگستر")
SYMBOLS = AUTOMOTIVE_SYMBOLS


def resolve_symbols(values: list[str] | None) -> tuple[str, ...]:
    """Return non-empty, unique symbols while preserving caller order."""
    source = AUTOMOTIVE_SYMBOLS if values is None else values
    result: list[str] = []
    for value in source:
        symbol = str(value).strip()
        if symbol and symbol not in result:
            result.append(symbol)
    if not result:
        raise ValueError("at least one non-empty symbol is required")
    return tuple(result)


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def _persist_terminal_report(
    run_dir: Path,
    report: dict[str, Any],
    status: str,
    error: BaseException | None = None,
) -> None:
    """Persist the last known state even when a run stops unexpectedly.

    ``progress.json`` is operational state, while ``attempt_report.json`` is
    the durable result of one attempt.  They intentionally receive the same
    terminal snapshot so a crashed/cancelled process cannot leave a stale
    ``running`` report that looks successful on resume.
    """
    report["status"] = status
    report["finished_at"] = datetime.now(TEHRAN).isoformat()
    if error is not None:
        report["terminal_error"] = {
            "type": type(error).__name__,
            "message": str(error)[:500],
        }
    _write_json(run_dir / "attempt_report.json", report)
    _write_json(run_dir / "progress.json", report)


def _now_tag() -> str:
    return datetime.now(TEHRAN).strftime("%Y%m%d")


def allocate_run_dir(output_root: Path, now: datetime | None = None) -> Path:
    """Return a fresh run directory without overwriting a same-day report."""
    current = now or datetime.now(TEHRAN)
    base_name = f"brsapi_trade_backfill_{current.strftime('%Y%m%d')}"
    candidate = output_root / base_name
    if not candidate.exists():
        return candidate

    suffix = current.strftime("%H%M%S")
    candidate = output_root / f"{base_name}_{suffix}"
    counter = 2
    while candidate.exists():
        candidate = output_root / f"{base_name}_{suffix}_{counter}"
        counter += 1
    return candidate


def resolve_run_dir(output_root: Path, requested: Path | None = None) -> Path:
    """Use an explicit interrupted run, otherwise allocate a fresh directory."""
    if requested is not None:
        return requested
    return allocate_run_dir(output_root)


def _history_trade_days(payload: Any, limit: int) -> list[str]:
    return list(_history_trade_totals(payload, limit))


def _history_trade_totals(payload: Any, limit: int) -> dict[str, tuple[int, int]]:
    records = TsetmcParser.parse_history_price(payload)
    days: dict[str, tuple[int, int]] = {}
    for row in records:
        try:
            trade_count = int(row.get("trade_count") or 0)
            trade_volume = int(row.get("trade_volume") or 0)
        except (TypeError, ValueError):
            continue
        date_text = str(row.get("date") or "").strip()
        if len(date_text) == 10 and trade_count > 0 and trade_volume > 0:
            days[date_text] = (trade_count, trade_volume)
    # History is normally newest first, but sorting makes resume deterministic.
    return {day: days[day] for day in sorted(days, reverse=True)[:limit]}


def should_fetch_transaction_day(
    expected: tuple[int, int],
    stored: tuple[int, int] | None,
    *,
    db_day_present: bool = False,
) -> bool:
    """Fetch when the DB has no complete count/volume match for the day."""
    if db_day_present:
        return False
    return stored != expected


def _raw_transaction_complete(path: Path, expected: tuple[int, int]) -> bool:
    """Treat an existing raw file as reusable only after count/volume validation."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        records = TsetmcParser.parse_transactions(payload)
        active = [record for record in records if not record.get("canceled")]
        return len(active) == expected[0] and sum(int(record.get("volume") or 0) for record in active) == expected[1]
    except (OSError, TypeError, ValueError, KeyError):
        return False


def _db_snapshot(symbols: tuple[str, ...]) -> dict[str, Any]:
    """Return an empty DB snapshot; date-scoped checks happen after History.

    A table-wide or symbol-wide aggregation is too expensive on the large
    intraday hypertable.  The downloader defers indexed existence checks until
    History supplies the exact candidate dates.
    """
    snapshot: dict[str, Any] = {"symbols": {symbol: {"transaction_days": [], "transaction_totals": {}} for symbol in symbols}}
    snapshot["history_rows"] = {}
    for value in snapshot["symbols"].values():
        value["transaction_day_count"] = 0
    return snapshot


def _db_transaction_days(symbol: str, expected_days: list[str]) -> set[str]:
    """Return DB days among an exact candidate list using the indexed path."""
    if not expected_days:
        return set()
    conn = psycopg2_connect(application_name="temce_brsapi_trade_day_preflight")
    configure_preflight_connection(conn)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT DISTINCT trade_date "
                "FROM public.brsapi_intraday_trades "
                "WHERE symbol = %s AND trade_date = ANY(%s::text[])",
                (symbol, expected_days),
            )
            return {str(trade_date) for (trade_date,) in cur.fetchall()}
    finally:
        conn.close()


def import_completed_day(run_dir: Path, symbol: str, day: str) -> dict[str, Any]:
    """Validate and idempotently import one finished raw transaction day."""
    from scripts.import_brsapi_transaction_artifacts import import_run

    report_path = run_dir / "db_import" / symbol / f"{day}.json"
    return import_run(
        run_dir,
        report_path,
        scan_existing=False,
        requested_symbols=[symbol],
        requested_days={symbol: {day}},
    )


class DayImportPipeline:
    """Run day imports sequentially while the next API request is in flight."""

    def __init__(self, run_dir: Path, symbol: str, symbol_report: dict[str, Any]) -> None:
        self.run_dir = run_dir
        self.symbol = symbol
        self.symbol_report = symbol_report
        self.pending: list[tuple[str, asyncio.Task[dict[str, Any]]]] = []
        self.previous: asyncio.Task[dict[str, Any]] | None = None

    async def schedule(self, day: str) -> None:
        prior = self.previous

        async def run_import() -> dict[str, Any]:
            if prior is not None:
                await prior
            return await asyncio.to_thread(import_completed_day, self.run_dir, self.symbol, day)

        task = asyncio.create_task(run_import())
        self.pending.append((day, task))
        self.previous = task

    async def flush(self) -> None:
        for day, task in self.pending:
            try:
                import_report = await task
                import_summary = import_report.get("summary", {})
                self.symbol_report.setdefault("database_imported_rows", 0)
                self.symbol_report["database_imported_rows"] += int(import_summary.get("imported", 0))
                if int(import_summary.get("failed", 0)):
                    self.symbol_report.setdefault("database_import_failures", 0)
                    self.symbol_report["database_import_failures"] += 1
                    self.symbol_report.setdefault("database_import_errors", []).append({
                        "date": day,
                        "summary": import_summary,
                    })
            except Exception as exc:  # raw artifact remains available for retry
                self.symbol_report.setdefault("database_import_failures", 0)
                self.symbol_report["database_import_failures"] += 1
                self.symbol_report.setdefault("database_import_errors", []).append({
                    "date": day,
                    "error": type(exc).__name__,
                    "reason": str(exc)[:300],
                })
        self.pending.clear()
        self.previous = None


def _archive_snapshot(symbols: tuple[str, ...], root: Path) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for symbol in symbols:
        paths = list(root.glob(f"**/{symbol}*.json")) + list(root.glob(f"**/{symbol}*.json.gz"))
        result[symbol] = {"file_count": len(set(paths)), "files": [str(p) for p in sorted(set(paths))[:50]]}
    return result


def configure_preflight_connection(conn: Any) -> None:
    """Use a read-only transaction with a bounded preflight query."""
    conn.set_session(readonly=True, autocommit=False)
    with conn.cursor() as cur:
        cur.execute("SET LOCAL statement_timeout='90000ms'")


async def run(
    symbols: tuple[str, ...],
    target_days: int,
    output_root: Path,
    requested_run_dir: Path | None = None,
    *,
    import_at_end: bool = False,
) -> dict[str, Any]:
    run_dir = resolve_run_dir(output_root, requested_run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    preflight = _db_snapshot(symbols)
    preflight["archive"] = _archive_snapshot(symbols, ROOT / "data" / "brsapi")
    _write_json(run_dir / "preflight.json", preflight)

    governor = get_budget_governor()
    before = await governor.stats()
    report: dict[str, Any] = {
        "status": "running",
        "artifact_dir": str(run_dir),
        "symbols": list(symbols),
        "target_days_per_symbol": target_days,
        "database_write": True,
        "database_import_policy": "after_symbol_download" if import_at_end else "after_each_day",
        "requests_policy": {"max_retries": 0, "skip_existing_db_days": True, "skip_existing_raw_days": True},
        "budget_before": before,
        "symbols_report": {},
    }
    _write_json(run_dir / "progress.json", report)

    old_enabled = brsapi_settings.enabled
    old_retries = brsapi_settings.max_retries
    brsapi_settings.enabled = True
    brsapi_settings.max_retries = 0
    client = BrsApiClient()
    terminal_status: str | None = None
    terminal_error: BaseException | None = None
    stop_requested = False
    try:
        await client.start()
        for symbol in symbols:
            symbol_dir = run_dir / "raw_transactions" / symbol
            history_file = run_dir / "history" / f"{symbol}.json"
            symbol_preflight = preflight["symbols"].get(symbol, {})
            existing_totals = symbol_preflight.get("transaction_totals", {})
            existing_db_days = set(symbol_preflight.get("transaction_days", []))
            symbol_report: dict[str, Any] = {
                "history_status": "not_started",
                "history_file": str(history_file),
                "existing_db_transaction_days": len(symbol_preflight.get("transaction_days", [])),
                "transaction_requests": 0,
                "transaction_days_skipped": 0,
                "transaction_days_saved": 0,
                "errors": [],
            }
            report["symbols_report"][symbol] = symbol_report
            import_pipeline = DayImportPipeline(run_dir, symbol, symbol_report)
            days_to_import: list[str] = []
            try:
                if history_file.exists():
                    payload = json.loads(history_file.read_text(encoding="utf-8"))
                    symbol_report["history_status"] = "reused_local"
                else:
                    result = await client.fetch(BrsApiEndpoints.HISTORY_PRICE, params={"l18": symbol, "type": "0"})
                    if not result.success or result.value is None:
                        symbol_report.update({"history_status": "failed", "error": result.error_code or result.error})
                        continue
                    payload = result.value.data
                    _write_json(history_file, payload)
                    symbol_report["history_status"] = "downloaded"
                expected_by_day = _history_trade_totals(payload, target_days)
                days = list(expected_by_day)
                existing_db_days = _db_transaction_days(symbol, days)
                symbol_preflight["transaction_days"] = sorted(existing_db_days)
                symbol_preflight["transaction_day_count"] = len(existing_db_days)
                symbol_report["existing_db_transaction_days"] = len(existing_db_days)
                symbol_report["history_trade_days"] = len(days)
                symbol_report["history_min_date"] = min(days) if days else None
                symbol_report["history_max_date"] = max(days) if days else None
            except Exception as exc:  # malformed history must not trigger transaction guesses
                symbol_report.update({"history_status": "failed", "error": type(exc).__name__, "reason": str(exc)[:300]})
                continue

            for day in days:
                raw_path = symbol_dir / f"{day}.json"
                expected = expected_by_day[day]
                if not should_fetch_transaction_day(
                    expected,
                    existing_totals.get(day),
                    db_day_present=day in existing_db_days,
                ):
                    symbol_report["transaction_days_skipped"] += 1
                    continue
                if raw_path.exists() and _raw_transaction_complete(raw_path, expected):
                    symbol_report["transaction_days_skipped"] += 1
                    if day not in existing_db_days:
                        if import_at_end:
                            days_to_import.append(day)
                        else:
                            await import_pipeline.schedule(day)
                    continue
                result = await client.fetch(
                    BrsApiEndpoints.TRANSACTION,
                    params={"l18": symbol, "date": day},
                )
                symbol_report["transaction_requests"] += 1
                if not result.success or result.value is None:
                    symbol_report["errors"].append({"date": day, "code": result.error_code, "error": result.error})
                    if result.error_code in {"quota_exhausted", "provider_blocked", "budget_soft_limit"}:
                        await import_pipeline.flush()
                        report["status"] = "stopped_budget_or_provider"
                        stop_requested = True
                        break
                    continue
                _write_json(raw_path, result.value.data)
                symbol_report["transaction_days_saved"] += 1
                if import_at_end:
                    days_to_import.append(day)
                else:
                    await import_pipeline.schedule(day)
                _write_json(run_dir / "progress.json", report)
            if import_at_end:
                for day in days_to_import:
                    await import_pipeline.schedule(day)
            await import_pipeline.flush()
            if stop_requested:
                break
    except asyncio.CancelledError as exc:
        terminal_status = "cancelled"
        terminal_error = exc
        raise
    except KeyboardInterrupt as exc:
        terminal_status = "interrupted"
        terminal_error = exc
        raise
    except Exception as exc:
        terminal_status = "failed"
        terminal_error = exc
        raise
    finally:
        try:
            await client.stop()
        finally:
            brsapi_settings.enabled = old_enabled
            brsapi_settings.max_retries = old_retries
        if terminal_status is not None:
            _persist_terminal_report(run_dir, report, terminal_status, terminal_error)

    after = await governor.stats()
    report["budget_after"] = after
    report["budget_delta"] = {
        "daily_count": int(after["global"]["daily_count"]) - int(before["global"]["daily_count"]),
        "5min_count": int(after["global"]["5min_count"]) - int(before["global"]["5min_count"]),
    }
    if report.get("status") == "running":
        report["status"] = "completed"
    _persist_terminal_report(run_dir, report, str(report["status"]))
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target-days", type=int, default=1000)
    parser.add_argument("--output-root", type=Path, default=Path("artifacts"))
    parser.add_argument("--run-dir", type=Path, help="resume an existing interrupted run directory")
    parser.add_argument("--symbols", nargs="+", help="symbols to download; default: five automotive symbols")
    parser.add_argument(
        "--import-at-end",
        action="store_true",
        help="download all selected transaction days for one symbol before importing them into PostgreSQL",
    )
    args = parser.parse_args()
    symbols = resolve_symbols(args.symbols)
    result = asyncio.run(
        run(
            symbols,
            args.target_days,
            args.output_root,
            args.run_dir,
            import_at_end=args.import_at_end,
        )
    )
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0 if result.get("status") in {"completed", "stopped_budget_or_provider"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
