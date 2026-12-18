"""Backfill intraday trades (ریز معاملات) for fund symbols from BrsApi.

Quota-safe operator script:

- one request per (fund symbol x Jalali trading day)
- hard ceiling of --max-requests (default 1,500 = the configured free-tier ceiling)
- stops automatically on budget exhaustion / 302 / 429 / 503
- writes rows to PostgreSQL ``brsapi_intraday_trades`` and a JSON copy of
  every raw response into ``json/brsapi/`` (same archive as the candle run)
- progress is derived from the database, so an interrupted run resumes

Usage (run from the repository root):
    python scripts/backfill_intraday_funds.py --max-requests 1500 --months 48
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from contextlib import suppress
from datetime import date, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import jdatetime
from sqlalchemy import text

import core.database as database
from brsapi.client import BrsApiClient
from brsapi.config import BrsApiEndpoints
from brsapi.json_sink import save_json
from brsapi.models.tsetmc import IntradayTradeModel
from brsapi.parsers.tsetmc import TsetmcParser
from brsapi.repositories.base import BulkUpsertRepository, RawPayloadRepository, SyncLogRepository

PROGRESS = ROOT / "json" / "brsapi" / "intraday_quota_progress.json"
MISSING = ROOT / "json" / "brsapi" / "intraday_missing_dates.json"
STOP_WORDS = ("exhaust", "budget", "302", "429", "503", "quota", "cooldown", "limit")
NO_DATA_WORDS = ("424", "dependency_failed", "no_data")


def validate_request_cap(max_requests: int, *, daily_limit: int = 1500) -> int:
    """Reject an operator cap that could exceed the configured free quota."""

    if max_requests < 1:
        raise ValueError("max_requests must be positive")
    if max_requests > daily_limit:
        raise ValueError(
            f"max_requests cannot exceed the configured daily limit ({daily_limit})"
        )
    return max_requests


def _safe(s: str) -> str:
    value = re.sub(r"[^\w\-.\u0600-\u06ff ]+", "_", s).strip().replace(" ", "_")
    return value[:60] or "unknown"


async def _fund_symbols(session) -> list[str]:
    stmt = text(
        """
        SELECT DISTINCT f.symbol
        FROM funds f
        JOIN (SELECT DISTINCT fund_id FROM fund_nav_history) n
          ON n.fund_id = f.id
        WHERE f.symbol IS NOT NULL AND btrim(f.symbol) <> ''
        ORDER BY f.symbol
        """
    )
    result = await session.execute(stmt)
    return [str(r[0]) for r in result if r[0]]


def _trading_days(months: int) -> list[date]:
    from domain.calendar.trading_calendar import TradingCalendar

    end = date.today()
    start = end - timedelta(days=int(months * 30.44) + 5)
    return TradingCalendar().get_trading_days_list(start, end)


async def _ins_id(session, symbol: str) -> str | None:
    row = (
        await session.execute(
            text(
                "SELECT ins_id FROM brsapi_symbol_snapshots "
                "WHERE symbol = :s AND ins_id IS NOT NULL LIMIT 1"
            ),
            {"s": symbol},
        )
    ).first()
    return str(row[0]) if row else None


async def _first_candle_date(session, symbol: str) -> str | None:
    """Earliest Jalali date we already know this fund actually traded.

    The provider answers ``HTTP 424 dependency_failed`` for days before a fund
    existed, and every such answer still costs one request from the daily
    quota. Anchoring the day loop to the first known candle avoids that waste.
    """
    row = (
        await session.execute(
            text(
                "SELECT min(date) FROM brsapi_candlesticks "
                "WHERE symbol = :s AND candle_type = '3' AND date IS NOT NULL"
            ),
            {"s": symbol},
        )
    ).first()
    return str(row[0]) if row and row[0] else None


async def _existing_dates(session, symbol: str) -> set[str]:
    rows = (
        await session.execute(
            text("SELECT DISTINCT trade_date FROM brsapi_intraday_trades WHERE symbol = :s"),
            {"s": symbol},
        )
    ).fetchall()
    out: set[str] = set()
    for (value,) in rows:
        if value:
            out.add(str(value))
            # history mixes Jalali and Gregorian spellings
            with suppress(Exception):
                out.add(jdatetime.date.fromgregorian(date=value).strftime("%Y-%m-%d"))
            if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                try:
                    y, m, d = map(int, value.split("-"))
                    out.add(jdatetime.date(y, m, d).togregorian().isoformat())
                except Exception:  # noqa: BLE001
                    pass
    return out


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-requests", type=int, default=1500)
    ap.add_argument("--months", type=int, default=28)
    ap.add_argument("--pause", type=float, default=0.5)
    ap.add_argument("--symbol-offset", type=int, default=0,
                    help="start at this index in the sorted fund symbol list")
    ap.add_argument("--symbol-limit", type=int, default=0,
                    help="only process this many symbols (0 = all remaining)")
    ap.add_argument("--worker-id", default="main",
                    help="suffix for per-worker progress / missing-date journals")
    args = ap.parse_args()
    try:
        validate_request_cap(args.max_requests)
    except ValueError as exc:
        ap.error(str(exc))

    progress_path = ROOT / "json" / "brsapi" / f"intraday_quota_progress_{args.worker_id}.json"
    missing_path = ROOT / "json" / "brsapi" / f"intraday_missing_dates_{args.worker_id}.json"

    await database.init_database()
    assert database.async_session_factory is not None
    client = BrsApiClient()
    await client.start()

    manifest: dict[str, Any] = {
        "source": "https://api.brsapi.ir/Tsetmc/Transaction.php",
        "started_at_utc": "",
        "finished_at_utc": "",
        "max_requests": args.max_requests,
        "months": args.months,
        "requests": 0,
        "symbols_ok": 0,
        "rows_inserted": 0,
        "empty_responses": 0,
        "failed": 0,
        "skipped_existing": 0,
        "skipped_before_listing": 0,
        "stop_reason": "max-requests",
        "last_symbol": "",
        "last_date": "",
        "errors": [],
    }
    from datetime import UTC, datetime

    manifest["started_at_utc"] = datetime.now(UTC).isoformat()
    try:
        async with database.async_session_factory() as session:
            symbols = await _fund_symbols(session)
        days = _trading_days(args.months)
        missing: dict[str, list[str]] = {}
        if args.symbol_offset:
            symbols = symbols[args.symbol_offset:]
        if args.symbol_limit:
            symbols = symbols[: args.symbol_limit]
        if missing_path.exists():
            try:
                missing = json.loads(missing_path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001 - corrupt journal → start fresh
                missing = {}

        def _save_missing() -> None:
            missing_path.parent.mkdir(parents=True, exist_ok=True)
            missing_path.write_text(json.dumps(missing, ensure_ascii=False), encoding="utf-8")

        print(f"worker={args.worker_id} fund_symbols={len(symbols)} trading_days={len(days)} "
              f"known_no_data={sum(len(v) for v in missing.values())}", flush=True)

        stop = False
        for sidx, symbol in enumerate(symbols, 1):
            if stop or manifest["requests"] >= args.max_requests:
                break
            async with database.async_session_factory() as session:
                existing = await _existing_dates(session, symbol)
                ins_id = await _ins_id(session, symbol)
                first_candle = await _first_candle_date(session, symbol)

            for d in days:
                if manifest["requests"] >= args.max_requests:
                    stop = True
                    break
                jd = jdatetime.date.fromgregorian(date=d)
                jalali = f"{jd.year:04d}-{jd.month:02d}-{jd.day:02d}"
                greg = d.isoformat()
                if first_candle and jalali < first_candle:
                    # Fund did not trade yet: the provider returns 424 and the
                    # daily quota is still charged. Skip without spending it.
                    manifest["skipped_before_listing"] += 1
                    continue
                if jalali in missing.get(symbol, ()):
                    manifest["skipped_existing"] += 1
                    continue
                if jalali in existing or greg in existing:
                    manifest["skipped_existing"] += 1
                    continue

                params = {"l18": symbol, "date": jalali}
                manifest["requests"] += 1
                manifest["last_symbol"] = symbol
                manifest["last_date"] = jalali
                try:
                    result = await client.fetch(BrsApiEndpoints.TRANSACTION, params=params)
                    if not result.success:
                        err = str(result.error)
                        if any(w in err.lower() for w in STOP_WORDS):
                            manifest["stop_reason"] = f"budget/guard: {err[:160]}"
                            stop = True
                            break
                        if any(w in err.lower() for w in NO_DATA_WORDS):
                            # Provider has no intraday archive for that old date.
                            # Journal it so the next day's quota is not wasted.
                            bucket = missing.setdefault(symbol, [])
                            if jalali not in bucket:
                                bucket.append(jalali)
                            manifest["no_data_dates"] = manifest.get("no_data_dates", 0) + 1
                            if manifest["no_data_dates"] % 50 == 0:
                                _save_missing()
                            continue
                        manifest["failed"] += 1
                        if len(manifest["errors"]) < 20:
                            manifest["errors"].append({"symbol": symbol, "date": jalali, "error": err[:300]})
                        continue

                    response = result.value
                    payload = response.data
                    save_json(
                        "tsetmc-intraday-trades",
                        payload,
                        extra=f"{args.symbol_offset + sidx:04d}_{_safe(symbol)}_{jalali}",
                    )
                    records = TsetmcParser.parse_transactions(payload)
                    for r in records:
                        r.pop("id", None)
                        r["symbol"] = symbol
                        r["trade_date"] = jalali
                        r["gregorian_date"] = d  # SQLAlchemy Date column needs a date object
                        if ins_id:
                            r["ins_id"] = ins_id

                    inserted = 0
                    if records:
                        payload_text = json.dumps(payload, ensure_ascii=False, default=str)
                        async with database.async_session_factory() as session:
                            inserted = await BulkUpsertRepository(session, IntradayTradeModel).bulk_insert(records)
                            await RawPayloadRepository(session).store(
                                endpoint=BrsApiEndpoints.TRANSACTION.path,
                                payload=payload_text,
                                status_code=response.status_code,
                                params=params,
                                receive_time=response.received_at,
                                response_latency_ms=response.elapsed_ms,
                            )
                            await SyncLogRepository(session).record(
                                endpoint=BrsApiEndpoints.TRANSACTION.path,
                                category="tsetmc",
                                status="success",
                                items_count=len(records),
                                duration_ms=response.elapsed_ms,
                                params=params,
                                outcome="backfill_success",
                            )
                            await session.commit()
                    else:
                        manifest["empty_responses"] += 1

                    manifest["symbols_ok"] += 1
                    manifest["rows_inserted"] += inserted
                    existing.add(jalali)
                    if manifest["requests"] % 25 == 0:
                        print(
                            f"worker={args.worker_id} req={manifest['requests']} sym={sidx}/{len(symbols)} "
                            f"{symbol} {jalali} rows={inserted} total_rows={manifest['rows_inserted']}",
                            flush=True,
                        )
                        progress_path.parent.mkdir(parents=True, exist_ok=True)
                        progress_path.write_text(
                            json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
                        )
                except Exception as exc:  # noqa: BLE001
                    msg = f"{type(exc).__name__}: {exc}"
                    if any(w in msg.lower() for w in STOP_WORDS):
                        manifest["stop_reason"] = f"budget/guard: {msg[:160]}"
                        stop = True
                        break
                    manifest["failed"] += 1
                    if len(manifest["errors"]) < 20:
                        manifest["errors"].append({"symbol": symbol, "date": jalali, "error": msg[:300]})

                if args.pause > 0:
                    await asyncio.sleep(args.pause)

        manifest["finished_at_utc"] = datetime.now(UTC).isoformat()
        _save_missing()
        progress_path.parent.mkdir(parents=True, exist_ok=True)
        progress_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
        save_json("tsetmc-intraday-trades-manifest", manifest, extra=f"funds-quota-{args.worker_id}")
        print(json.dumps({k: v for k, v in manifest.items() if k != "errors"}, ensure_ascii=False), flush=True)
        return 0
    finally:
        await client.stop()
        await database.close_database()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
