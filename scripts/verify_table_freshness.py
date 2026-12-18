#!/usr/bin/env python
"""
Verify Table Freshness — صحت‌سنجی تازگی و عمق دادهٔ جداول
==========================================================

For every table that stores time-series data, reports:
  rows (estimate) · date column · max date · min date · span (months) · status

Status rules:
  OK           — max date is today (or the latest expected trading day) AND span ≥ 1 month
  STALE        — max date older than the expected trading day
  NO_HISTORY   — span < 1 month
  EMPTY        — no rows
  SKIP         — operational/config table (no market-time semantics)

Usage:
    python scripts/verify_table_freshness.py            # full report
    python scripts/verify_table_freshness.py --failures # only problem tables
    python scripts/verify_table_freshness.py --failures --max-seconds 90
"""
from __future__ import annotations

import argparse
import asyncio
import io
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")


# Business-date column priority — prefer semantic market dates over bookkeeping ones.
DATE_COL_PRIORITY = [
    "gregorian_date", "trade_date", "date", "date_begin", "started_at",
    "fetched_at", "created_at", "last_sync", "completed_at", "updated_at",
]

# Tables without market-time semantics (config, infra, results) — report but never fail.
SKIP_TABLES = {
    "alembic_version", "alembic", "auth_password_resets", "auth_refresh_tokens",
    "brsapi_daily_usage", "brsapi_sync_log", "brsapi_raw_payloads",
    "data_freshness", "data_gaps", "data_lineage", "data_quality_log",
    "audit_logs", "audit_trail", "idempotency_keys", "migrations",
    "rate_limit_counters", "sessions", "settings", "system_settings",
    "user_sessions", "webauthn_credentials", "watchlist_items", "watchlists",
    "user_settings", "user_profiles", "users", "roles", "permissions",
    "notifications", "notification_channels", "outbound_emails", "outbox_events",
    "job_runs", "job_definitions", "scheduler_state", "idempotency",
    "checkpoints", "correlation_matrix", "calibration_models", "compare_results",
    "decision_architectures", "decision_results", "analysis_reports",
    "backtest_runs", "backtest_trades", "alert_analyses", "alert_engine_settings",
    "alert_equity_state", "alert_history", "alert_ledger_entries", "alert_monitors",
    "alert_notifications", "alerts", "chart_of_accounts", "transactions",
    "contracts", "account_mappings", "currency_manual_positions",
    "corporate_action_events", "corporate_actions", "strategy_signals",
    "screen_results", "screener_runs", "feature_store", "ml_models",
    "ml_predictions", "fund_positions", "portfolio", "portfolio_positions",
    "portfolio_snapshots", "broker_accounts", "broker_orders", "broker_trades",
}

# For these tables the freshest state IS a snapshot — today-or-latest-trading-day applies,
# but a long min-date is meaningless (snapshots are refreshed, not appended).
SNAPSHOT_TABLES = {
    "brsapi_symbol_snapshots", "brsapi_option_snapshots", "brsapi_symbol_details",
    "brsapi_ime_futures", "brsapi_ime_options", "brsapi_ime_certificates",
    "brsapi_ime_funds", "brsapi_ime_physical_trades", "brsapi_commodity_prices",
    "brsapi_crypto_prices", "brsapi_currency_prices", "brsapi_gold_coin_prices",
    "brsapi_gold_currency_pro_prices", "brsapi_shareholder_records",
    "brsapi_gold_24h", "brsapi_currency_24h",
    "brsapi_gold_currency_pro_history_24h",
}


async def _connect_read_only(url: str):
    """Open a bounded, read-only connection for the operational audit.

    The freshness audit must not be able to mutate the target database, and a
    slow catalog/table query must not leave the post-market job hanging
    indefinitely.  The command remains a diagnostic: a timeout is reported as
    an unsuccessful audit by the caller.
    """

    import asyncpg

    return await asyncpg.connect(
        url,
        timeout=15,
        server_settings={
            "default_transaction_read_only": "on",
            "statement_timeout": "5000",
        },
    )


async def _table_has_rows(conn, table: str) -> bool:
    """Probe emptiness without scanning the table's date columns."""
    row = await conn.fetchrow(f"SELECT 1 AS present FROM {table} LIMIT 1")
    return row is not None


def latest_trading_day(today: date, hour: int = 12) -> date:
    """Iran market: Sat–Wed trading. Thursday/Friday are the weekend.

    On a trading day after the session data lands (~midday), 'today' is
    expected. On Thu/Fri — or before today's session has produced data —
    the previous trading day is acceptable for history tables.
    """
    d = today
    if hour < 12:  # session data not in yet — fall back to previous trading day
        d -= timedelta(days=1)
    while d.weekday() in (3, 4):  # Thu=3, Fri=4
        d -= timedelta(days=1)
    return d


async def verify(failures_only: bool, *, max_seconds: float = 90.0) -> int:
    """Run the audit with a bounded wall-clock duration.

    A catalog with a large or pathological table must not block the
    post-market scheduler indefinitely.  ``2`` is reserved for an audit that
    could not finish; the CLI maps every non-zero result to failure.
    """

    try:
        return await asyncio.wait_for(
            _verify_unbounded(failures_only),
            timeout=max_seconds,
        )
    except TimeoutError:
        print(f"freshness audit timed out after {max_seconds:g}s")
        return 2


async def _verify_unbounded(failures_only: bool) -> int:
    url = None
    with (_PROJECT_ROOT / ".env").open(encoding="utf-8", errors="replace") as env_file:
        for line in env_file:
            if line.startswith("DATABASE_URL="):
                url = line.split("=", 1)[1].strip().strip('"').strip("'")
                break
    url = url.replace("postgresql+asyncpg://", "postgresql://")
    conn = None
    try:
        conn = await _connect_read_only(url)

        tables = await conn.fetch(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema='public' ORDER BY table_name"
        )
        cols = await conn.fetch(
            "SELECT table_name, column_name, data_type FROM information_schema.columns "
            "WHERE table_schema='public' ORDER BY table_name, ordinal_position"
        )
        from collections import defaultdict
        tcols = defaultdict(list)
        for c in cols:
            tcols[c["table_name"]].append(c)

        today = date.today()
        expected = latest_trading_day(today, hour=datetime.now().hour)
        problems = 0

        print(f"today={today.isoformat()}  expected-latest-trading-day={expected.isoformat()}")
        print("=" * 110)
        print(f"{'table':45s} {'rows':>10s} {'date col':16s} {'min':12s} {'max':12s} {'span':>6s}  status")
        print("-" * 110)

        for trow in tables:
            t = trow["table_name"]
            candidates = [
                c for c in tcols.get(t, [])
                if c["data_type"] in ("date", "timestamp without time zone", "timestamp with time zone")
            ]
            if not candidates:
                continue
            skip = t in SKIP_TABLES
            ordered = sorted(
                candidates,
                key=lambda c: DATE_COL_PRIORITY.index(c["column_name"])
                if c["column_name"] in DATE_COL_PRIORITY else 99,
            )
            result = None
            try:
                has_rows = await _table_has_rows(conn, t)
            except Exception:
                # Preserve the existing per-column fallback when the cheap
                # probe is unavailable, while keeping the audit read-only.
                has_rows = None
            if has_rows is False:
                result = (0, "-", "-", "-", 0.0, "EMPTY")
            for c in ordered:
                if result is not None:
                    break
                col = c["column_name"]
                try:
                    row = await conn.fetchrow(
                        f"SELECT (SELECT greatest(reltuples, 0)::bigint FROM pg_class cc "
                        f"JOIN pg_namespace nn ON nn.oid = cc.relnamespace "
                        f"WHERE nn.nspname='public' AND cc.relname='{t}') AS n, "
                        f"min({col}) AS mn, max({col}) AS mx FROM {t}"
                    )
                except Exception:
                    continue
                if row["mx"] is None:
                    continue
                mx = row["mx"]
                mn = row["mn"]
                mx_d = mx.date() if isinstance(mx, datetime) else mx
                mn_d = mn.date() if isinstance(mn, datetime) else mn
                span_days = (mx_d - mn_d).days if mn_d else 0
                span_months = span_days / 30.0
                is_fresh = mx_d >= expected - timedelta(days=1)
                if skip:
                    status = "SKIP"
                elif row["n"] == 0:
                    status = "EMPTY"
                elif not is_fresh:
                    status = f"STALE({(expected - mx_d).days}d)"
                elif t not in SNAPSHOT_TABLES and span_months < 1:
                    status = f"NO_HISTORY({span_months:.1f}mo)"
                else:
                    status = "OK"
                result = (row["n"], col, str(mn_d), str(mx_d), span_months, status)
                if status not in ("EMPTY",):
                    break
            if result is None:
                result = (0, "-", "-", "-", 0.0, "EMPTY")

            n, col, mn_s, mx_s, span, status = result
            flagged = status not in ("OK", "SKIP") and not skip
            if flagged:
                problems += 1
            if failures_only and (skip or not flagged):
                continue
            mark = "❌" if flagged else ("·" if skip else "✅")
            print(f"{mark} {t:43s} {n:>10,} {col:16s} {mn_s:12s} {mx_s:12s} {span:>5.1f}m  {status}")

        print("=" * 110)
        print(f"problem tables: {problems}")
        return problems
    finally:
        if conn is not None:
            await conn.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--failures", action="store_true", help="show only problem tables")
    parser.add_argument("--max-seconds", type=float, default=90.0)
    args = parser.parse_args()
    problems = asyncio.run(verify(args.failures, max_seconds=args.max_seconds))
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
