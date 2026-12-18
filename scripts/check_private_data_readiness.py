"""Read-only data gate and in-memory engine smoke replay for private stock analysis."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import subprocess
import sys
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SOURCE = "public.vw_daily_history_adjusted"
FIELDS = ("trade_date", "trade_date_shamsi", "price_first_adj", "price_max_adj",
          "price_min_adj", "price_last_adj", "trade_volume", "trade_value")
PRICE_SQL = f"""
SELECT {', '.join(FIELDS)}
FROM {SOURCE}
WHERE symbol = $1 AND trade_date BETWEEN $2 AND $3 AND price_last IS NOT NULL
ORDER BY trade_date, id
"""
FRESHNESS_SQL = """
SELECT max(fetched_at) AT TIME ZONE 'Asia/Tehran' AS latest_local
FROM public.brsapi_symbol_snapshots
WHERE fetched_at >= ($1::date::timestamp AT TIME ZONE 'Asia/Tehran')
  AND fetched_at < (($1::date + 1)::timestamp AT TIME ZONE 'Asia/Tehran')
"""


def db_url() -> str:
    """Read the repository's usual DSN without exposing it in output."""
    url = os.environ.get("DATABASE_URL")
    if not url:
        with (ROOT / ".env").open(encoding="utf-8-sig") as file:
            for line in file:
                key, _, value = line.partition("=")
                if key.strip() == "DATABASE_URL":
                    url = value.strip().strip('"').strip("'")
                    break
    if not url:
        raise ValueError("DATABASE_URL is unset")
    url = url.replace("postgresql+asyncpg://", "postgresql://", 1)
    if not url.startswith(("postgresql://", "postgres://")):
        raise ValueError("expected PostgreSQL DATABASE_URL")
    return url


def status(state: str, reason: str, **details: Any) -> dict[str, Any]:
    return {"status": state, "reason": reason, **details}


def report_result(checks: dict[str, Any]) -> str:
    states = {check["status"] for check in checks.values()}
    return "NO-GO" if "NO-GO" in states else "UNKNOWN" if "UNKNOWN" in states else "PASS"


def fingerprint(rows: list[tuple]) -> str:
    encoded = json.dumps(rows, default=str, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def validate_prices(first: list[tuple], second: list[tuple], *, start: date,
                    end: date, min_bars: int) -> tuple[dict, dict]:
    days = [row[0] for row in first]
    problems = []
    if len(days) < min_bars:
        problems.append("not enough bars")
    if days != sorted(set(days)):
        problems.append("duplicate or unordered trading days")
    if days and (days[0] < start or days[-1] != end):
        problems.append("expected trading day not found or input outside requested window")
    values_ok = all(
        all(value is not None and math.isfinite(float(value)) and float(value) > 0
            for value in row[2:6])
        and float(row[4]) <= min(float(row[2]), float(row[5]))
        and max(float(row[2]), float(row[5])) <= float(row[3])
        and row[6] is not None and math.isfinite(float(row[6])) and float(row[6]) >= 0
        for row in first
    )
    if not values_ok:
        problems.append("invalid adjusted OHLC or volume")
    details = {
        "source": SOURCE,
        "price_basis": "corporate-action adjusted OHLC (last trade close)",
        "window_start": start,
        "window_end": end,
        "row_count": len(first),
        "first_trade_day": days[0] if days else None,
        "last_trade_day": days[-1] if days else None,
    }
    price_check = status("NO-GO" if problems else "PASS", "; ".join(problems) or "input window validated", **details)
    if not first or not second:
        replay = status("UNKNOWN", "cannot compare empty input", engine_replayed=False)
    else:
        try:
            a, b = fingerprint(first), fingerprint(second)
        except ValueError:
            replay = status("NO-GO", "non-finite input cannot be fingerprinted", engine_replayed=False)
        else:
            replay = status("PASS" if a == b else "NO-GO",
                            "two ordered reads in the same PostgreSQL snapshot",
                            first_sha256=a, second_sha256=b, engine_replayed=False)
    return price_check, replay


def validate_freshness(latest: datetime | None, day: date, cutoff: time) -> dict:
    minimum = datetime.combine(day, cutoff)
    return status("PASS" if latest is not None and latest >= minimum else "NO-GO",
                  "last capture compared with explicit Tehran-time cutoff",
                  latest_capture_tehran=latest, minimum_capture_tehran=minimum)


async def check_engine_replay(symbol: str, rows: list[tuple]) -> dict:
    """Repeat an in-memory engine smoke trade; compare only economic outcomes."""
    if len(rows) < 3:
        return status("UNKNOWN", "three valid candles are required for an entry and exit", engine_replayed=False)
    days = [row[0] for row in rows]
    prices, _ = validate_prices(rows, rows, start=days[0], end=days[-1], min_bars=3)
    if prices["status"] != "PASS":
        return status("NO-GO", "invalid candles cannot be replayed", engine_replayed=False)
    try:
        # Script mode puts scripts/, not necessarily the project root, on sys.path.
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from backtesting.engine.backtest_engine import BacktestEngine
        from backtesting.strategies.signal_strategy import SignalStrategy

        bars = [
            {"timestamp": datetime.combine(row[0], time(9), tzinfo=UTC),
             "open": float(row[2]), "high": float(row[3]), "low": float(row[4]),
             "close": float(row[5]), "volume": int(row[6]),
             "prices": {symbol: float(row[5])}, "instrument_id": symbol}
            for row in rows
        ]
        starts = [i == 0 for i in range(len(bars))]
        exits = [i == len(bars) - 2 for i in range(len(bars))]
        capital = max(1_000_000_000.0, 100 * max(bar["open"] for bar in bars))

        async def run() -> tuple[str, int, float]:
            strategy = SignalStrategy(starts, exits, name="readiness_smoke",
                                      instrument_id=symbol, sizing_method="fixed", sizing_value=1)
            outcome = await BacktestEngine(initial_capital=capital).run(strategy, bars)
            # Ignore random order IDs and wall-clock completion metadata.
            economics = [(outcome.final_capital, outcome.total_return, outcome.total_trades)]
            economics.extend((p.timestamp, p.nav, p.cash, p.positions_value) for p in outcome.equity_curve)
            economics.extend((t.timestamp, t.side.value, t.quantity, t.price, t.commission, t.net_pnl)
                             for t in outcome.trades)
            return fingerprint(economics), outcome.total_trades, outcome.total_return_pct

        digest_a, trades_a, return_pct = await run()
        digest_b, trades_b, _ = await run()
    except Exception as exc:
        return status("UNKNOWN", "in-memory engine replay could not finish",
                      error_type=type(exc).__name__, engine_replayed=False)
    passed = digest_a == digest_b and trades_a == trades_b == 2
    return status("PASS" if passed else "NO-GO",
                  "two in-memory runs of a fixed smoke strategy; expected one buy and one sell",
                  engine="backtesting.engine.backtest_engine.BacktestEngine",
                  engine_replayed=True, production_strategy_replayed=False,
                  first_sha256=digest_a, second_sha256=digest_b,
                  first_fills=trades_a, second_fills=trades_b, total_return_pct=return_pct)


def compare_schema_versions(live: list[str], heads: list[str]) -> dict:
    versions = {"live_versions": sorted(set(live)), "checkout_heads": sorted(set(heads))}
    if not live or not heads:
        return status("UNKNOWN", "database or checkout revision could not be established", **versions)
    aligned = set(live) == set(heads)
    return status("PASS" if aligned else "NO-GO",
                  "configured database migration revisions compared with checkout heads", **versions)


def checkout_heads() -> list[str]:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from alembic.script import ScriptDirectory

    return list(ScriptDirectory(str(ROOT / "migrations")).get_heads())


async def database_checks(symbol: str, start: date, day: date, min_bars: int, cutoff: time) -> dict:
    import asyncpg

    conn = await asyncpg.connect(db_url(), timeout=12, command_timeout=20,
                                 server_settings={"default_transaction_read_only": "on",
                                                  "statement_timeout": "18000"})
    try:
        # Row consistency is guaranteed inside this snapshot, not across future imports.
        async with conn.transaction(isolation="repeatable_read", readonly=True):
            latest = await conn.fetchval(FRESHNESS_SQL, day)
            live_versions = []
            if await conn.fetchval("SELECT to_regclass('public.alembic_version') IS NOT NULL"):
                live_versions = [row[0] for row in await conn.fetch(
                    "SELECT version_num FROM public.alembic_version ORDER BY version_num"
                )]
            first = [tuple(row) for row in await conn.fetch(PRICE_SQL, symbol, start, day)]
            second = [tuple(row) for row in await conn.fetch(PRICE_SQL, symbol, start, day)]
            prices, replay = validate_prices(first, second, start=start, end=day, min_bars=min_bars)
    finally:
        await conn.close()
    smoke = await check_engine_replay(symbol, first)
    try:
        schema = compare_schema_versions(live_versions, checkout_heads())
    except Exception as exc:
        schema = status("UNKNOWN", "checkout migration heads could not be read", error_type=type(exc).__name__)
    return {"freshness": validate_freshness(latest, day, cutoff), "price_input": prices,
            "input_reproducibility": replay, "engine_reproducibility": smoke,
            "schema_alignment": schema}


def validate_coverage(report: dict, day: date, minimum: float) -> dict:
    if report.get("schema_version") != 1 or report.get("trade_date") != day.isoformat():
        return status("UNKNOWN", "coverage for expected market date unavailable")
    try:
        official = report["counts"]["official_traded_ids"]
        overlap = report["counts"]["overlap"]
        matched = report["counts"]["matched"]
        mismatches = report["counts"]["mismatched"]
        if any(type(v) is not int for v in (official, overlap, matched, mismatches)):
            raise ValueError
        if not (official > 0 and 0 <= matched <= overlap <= official
                and 0 <= mismatches <= overlap and matched + mismatches == overlap):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        return status("UNKNOWN", "coverage counts unavailable or invalid")
    ratio = overlap / official
    ok = ratio >= minimum and mismatches == 0
    return status("PASS" if ok else "NO-GO", "official traded universe compared with latest local snapshots",
                  matched=matched, official_traded=official, mismatched=mismatches,
                  missing_official=official - overlap, ratio=ratio, minimum=minimum,
                  reference_sha256=report.get("sources", {}).get("official", {}).get("sha256"))


def read_coverage(day: date, report_file: Path | None) -> dict:
    if report_file is not None:
        return json.loads(report_file.read_text(encoding="utf-8-sig"))
    result = subprocess.run(
        [sys.executable, "-B", str(ROOT / "scripts" / "audit_tsetmc_coverage.py"),
         "--date", day.isoformat()],
        cwd=ROOT, timeout=100, check=False, capture_output=True, encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    return json.loads(result.stdout)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", type=date.fromisoformat, required=True, help="Expected completed trading day, YYYY-MM-DD")
    parser.add_argument("--symbol", required=True, help="Exact BRSAPI history symbol")
    parser.add_argument("--coverage-json", type=Path, help="Use a saved report for the same day instead of fetching")
    parser.add_argument("--min-coverage", type=float, default=0.99)
    parser.add_argument("--min-bars", type=int, default=60)
    parser.add_argument("--lookback-days", type=int, default=120)
    parser.add_argument("--capture-cutoff", type=time.fromisoformat, default=time(13),
                        help="Expected earliest whole-market final capture, in Tehran time")
    args = parser.parse_args(argv)
    if not args.symbol.strip() or not (0 < args.min_coverage <= 1) or args.min_bars < 2:
        parser.error("nonempty symbol, coverage in (0, 1], and min-bars >= 2 required")
    if args.lookback_days < args.min_bars or args.lookback_days > 3660 or args.capture_cutoff.tzinfo:
        parser.error("lookback-days must be in [min-bars, 3660], and cutoff must be a local time")
    try:
        coverage = validate_coverage(read_coverage(args.date, args.coverage_json), args.date, args.min_coverage)
    except Exception as exc:
        coverage = status("UNKNOWN", "coverage could not be collected", error_type=type(exc).__name__)
    try:
        db = asyncio.run(database_checks(args.symbol, args.date - timedelta(days=args.lookback_days - 1),
                                         args.date, args.min_bars, args.capture_cutoff))
    except Exception as exc:
        db = {key: status("UNKNOWN", "read-only database checks could not finish", error_type=type(exc).__name__)
              for key in ("freshness", "price_input", "input_reproducibility",
                          "engine_reproducibility", "schema_alignment")}
    checks = {"coverage": coverage, **db}
    result = report_result(checks)
    print(json.dumps({"status": result, "market_date": args.date, "symbol": args.symbol,
                      "scope": "private-stock-inputs-only", "checks": checks,
                      "limitations": ["engine replay is a fixed smoke strategy, not production replay or deployment validation",
                                      "freshness uses download time, not each instrument's market timestamp"]},
                     default=str, ensure_ascii=True, indent=2))
    return {"PASS": 0, "NO-GO": 1, "UNKNOWN": 2}[result]


if __name__ == "__main__":
    raise SystemExit(main())
