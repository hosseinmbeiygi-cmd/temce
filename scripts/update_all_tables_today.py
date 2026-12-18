#!/usr/bin/env python
"""
Update All Tables To Today — بروزرسانی تمام جداول با دادهٔ امروز
================================================================

Driver that brings every BrsApi-fed table up to today's trading date with
at least one month of history, respecting the provider's daily request
budget (1,500 requests / Tehran calendar day).

Phases (in budget-priority order):
  1. bulk     — all snapshots (TSETMC symbols, index×2, options, IME×5,
                commodities, crypto, gold/currency(+pro), gold-coin &
                currency history, codal)                  ~50 requests
  2. history  — per-symbol FULL daily series for ALL symbols:
                HistoryPrice → brsapi_historical_daily
                Candlestick(type=3) → brsapi_candlesticks
                HistoryRealLegal → brsapi_historical_real_legal
  3. nav      — NAV for fund/ETF symbols (skips symbols already synced today)
  4. extra    — budget permitting: Shareholder, SymbolDetail,
                Transactions (today's intraday trades)
  5. quotes   — bridge: latest brsapi_symbol_snapshots → legacy `quotes`

The run is resumable: re-running skips nothing (dedup_seconds=0) but the
budget governor stops it safely; just rerun with the missing phases.

Usage:
    python scripts/update_all_tables_today.py
    python scripts/update_all_tables_today.py --phases history
    python scripts/update_all_tables_today.py --max-symbols 300 --phases bulk,nav
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import sys
import time
from datetime import date, timedelta
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

from logging import INFO, FileHandler, Formatter, StreamHandler, getLogger

from sqlalchemy import text

from brsapi.client import get_client
from brsapi.config import BrsApiSettings
from brsapi.rate_limiter import DEFAULT_GLOBAL_DAILY_LIMIT
from brsapi.services.sync_service import BrsApiSyncService, SyncReport

logger = getLogger("update_all_tables_today")

WORKERS = 3  # concurrent per-symbol workers (set by --workers)


def resolve_provider_daily_limit() -> int:
    """Return the validated provider-safe daily limit for this runner."""
    configured = BrsApiSettings().global_daily_limit
    return min(configured, DEFAULT_GLOBAL_DAILY_LIMIT)


# ── Budget governor (provider-side daily cap) ────────────────────────────────
class Budget:
    def __init__(self, cap: int):
        self.cap = cap
        self.used = 0

    @property
    def remaining(self) -> int:
        return max(0, self.cap - self.used)

    def consume(self, report: SyncReport | list[SyncReport]) -> None:
        for r in (report if isinstance(report, list) else [report]):
            if not r.skipped:  # skipped = dedup hit, no API call
                self.used += 1

    def exhausted(self) -> bool:
        return self.remaining <= 0


class CircuitBreaker:
    """Pause on provider-wide failures, abort a phase when hopeless."""

    def __init__(self, pause_after: int = 30, abort_after: int = 150, pause_seconds: float = 120.0):
        self.pause_after = pause_after
        self.abort_after = abort_after
        self.pause_seconds = pause_seconds
        self._consecutive = 0

    def record(self, report: SyncReport | list[SyncReport]) -> None:
        for r in (report if isinstance(report, list) else [report]):
            if r.success or r.skipped:
                self._consecutive = 0
            else:
                self._consecutive += 1

    async def check(self) -> bool:
        """Return False when the current phase should be aborted."""
        if self._consecutive >= self.abort_after:
            return False
        if self._consecutive >= self.pause_after:
            logger.warning("⏸  %d consecutive failures — pausing %.0fs", self._consecutive, self.pause_seconds)
            await asyncio.sleep(self.pause_seconds)
            self._consecutive = self.pause_after // 2  # give the provider a chance to recover
        return True


async def baseline_usage_last_24h(session) -> int:
    """Requests already spent in the rolling 24h window (from sync_log)."""
    try:
        val = await session.execute(text(
            "SELECT count(*) FROM brsapi_sync_log "
            "WHERE started_at > now() - interval '24 hours' "
            "AND outcome NOT IN ('skipped')"
        ))
        return int(val.scalar() or 0)
    except Exception:
        logger.warning("Could not read baseline usage from brsapi_sync_log", exc_info=True)
        return 0


async def get_symbols(session, limit: int | None = None) -> list[str]:
    stmt = text(
        "SELECT DISTINCT symbol FROM brsapi_symbol_snapshots "
        "WHERE symbol IS NOT NULL AND symbol != '' ORDER BY symbol"
    )
    if limit:
        stmt = text(
            "SELECT DISTINCT symbol FROM brsapi_symbol_snapshots "
            "WHERE symbol IS NOT NULL AND symbol != '' ORDER BY symbol LIMIT :limit"
        )
        result = await session.execute(stmt, {"limit": limit})
    else:
        result = await session.execute(stmt)
    return [row[0] for row in result]


async def get_symbols_by_liquidity(session, limit: int | None = None) -> list[str]:
    """Symbols ordered by today's (or latest) snapshot trade_value DESC —
    used by the `extra` phase so scarce budget goes to active symbols first."""
    stmt = text(
        "SELECT symbol FROM brsapi_symbol_snapshots "
        "WHERE symbol IS NOT NULL AND symbol != '' "
        "GROUP BY symbol ORDER BY max(coalesce(trade_value, 0)) DESC"
    )
    if limit:
        stmt = text(
            "SELECT symbol FROM brsapi_symbol_snapshots "
            "WHERE symbol IS NOT NULL AND symbol != '' "
            "GROUP BY symbol ORDER BY max(coalesce(trade_value, 0)) DESC LIMIT :limit"
        )
        result = await session.execute(stmt, {"limit": limit})
    else:
        result = await session.execute(stmt)
    return [row[0] for row in result]


def _describe(report: SyncReport | list[SyncReport]) -> str:
    reports = report if isinstance(report, list) else [report]
    parts = [f"{'OK' if r.success else f'FAIL({r.error})'} ({r.items_count} items)" for r in reports]
    return ", ".join(parts)


# ── Phase 1: bulk snapshots ──────────────────────────────────────────────────
async def phase_bulk(svc: BrsApiSyncService, session, budget: Budget, cb: CircuitBreaker) -> bool:
    steps: list[tuple[str, object]] = [
        ("AllSymbols(type=1)", lambda: svc.sync_all_symbols(session, symbol_type="1")),
        ("Index(type=1)", lambda: svc.sync_index(session, index_type="1")),
        ("Index(type=2)", lambda: svc.sync_index(session, index_type="2")),
        ("Options(TSETMC)", lambda: svc.sync_options(session)),
        ("IME_Futures", lambda: svc.sync_ime_futures(session)),
        ("IME_Options", lambda: svc.sync_ime_options(session)),
        ("IME_Certificates", lambda: svc.sync_ime_certificates(session)),
        ("IME_Funds", lambda: svc.sync_ime_funds(session)),
        ("IME_Physical", lambda: svc.sync_ime_physical(session)),
        ("Commodities", lambda: svc.sync_commodities(session)),
        ("Cryptocurrencies", lambda: svc.sync_crypto(session)),
        ("Gold_Currency/gold", lambda: svc.sync_gold_currency(session)),
        ("GoldCoinHistory(40d)", lambda: svc.sync_gold_coin_history(
            session, date_start=(date.today() - timedelta(days=40)).isoformat())),
        ("CurrencyHistory(40d)", lambda: svc.sync_currency_history(
            session, date_start=(date.today() - timedelta(days=40)).isoformat())),
        ("Codal", lambda: svc.sync_codal(session, max_pages=5)),
    ]
    return await _run_steps(svc, session, budget, cb, steps)


async def phase_gold_pro(svc: BrsApiSyncService, session, budget: Budget, cb: CircuitBreaker) -> bool:
    """Gold_Currency_Pro: current prices + 24h/daily history per Pro symbol."""
    steps: list[tuple[str, object]] = [
        ("Gold_Currency_Pro", lambda: svc.sync_gold_currency_pro(session)),
    ]
    ok = await _run_steps(svc, session, budget, cb, steps)
    if not ok or budget.exhausted():
        return ok

    from sqlalchemy import distinct, select

    from brsapi.models import GoldCurrencyProPriceModel
    result = await session.execute(select(distinct(GoldCurrencyProPriceModel.symbol)).limit(10))
    pro_symbols = [row[0] for row in result if row[0]]
    logger.info("Gold_Currency_Pro history for %d symbols", len(pro_symbols))
    for psym in pro_symbols:
        if budget.exhausted():
            break
        for label, call in (
            (f"Pro_24h({psym})", lambda s=psym: svc.sync_gold_currency_pro_history_24h(session, symbol=s)),
            (f"Pro_Daily({psym})", lambda s=psym: svc.sync_gold_currency_pro_daily_history(session, symbol=s)),
        ):
            report = await call()
            budget.consume(report)
            cb.record(report)
            logger.info("   %s: %s [budget %d/%d]", label, _describe(report), budget.used, budget.cap)
            await asyncio.sleep(0.3)
    await session.commit()
    return True


# ── Per-symbol phases ────────────────────────────────────────────────────────
async def _run_per_symbol(
    svc: BrsApiSyncService, session_factory, budget: Budget, cb: CircuitBreaker,
    symbols: list[str], label: str, call_factory, workers: int | None = None, sleep_s: float = 0.3,
) -> bool:
    workers = workers or WORKERS  # late-bind so --workers applies
    """Run one endpoint across the symbol universe with N concurrent workers.

    ``call_factory(session, symbol)`` must be safe to call concurrently —
    each worker uses its own DB session; the in-process rate limiter stays
    the single pacing authority.
    """
    total = len(symbols)
    logger.info("▶ %s — %d symbols × %d workers (budget %d/%d remaining)",
                label, total, workers, budget.used, budget.cap)
    t0 = time.monotonic()
    progress = {"i": 0, "ok": 0, "fail": 0}
    stop = {"abort": False}
    # Shared iterator — the event loop is single-threaded and there is no
    # await between next() and the fetch, so workers never grab the same symbol.
    symbol_iter = iter(symbols)

    async def worker() -> None:
        async with session_factory() as wsession:
            while not (budget.exhausted() or stop["abort"]):
                symbol = next(symbol_iter, None)
                if symbol is None:
                    return
                try:
                    report = await call_factory(wsession, symbol)
                except Exception as exc:
                    report = SyncReport(endpoint=label, success=False, outcome="exception",
                                        error=str(exc), duration_ms=0)
                budget.consume(report)
                cb.record(report)
                progress["i"] += 1
                if report.success:
                    progress["ok"] += 1
                else:
                    progress["fail"] += 1
                if progress["i"] % 100 == 0 or progress["i"] == total:
                    rate = progress["i"] / max(time.monotonic() - t0, 1e-9) * 60
                    eta_min = (total - progress["i"]) / max(rate, 1e-9)
                    logger.info("   %s %d/%d (ok=%d fail=%d, %.0f req/min, ETA %.0f min, budget %d/%d)",
                                label, progress["i"], total, progress["ok"], progress["fail"],
                                rate, eta_min, budget.used, budget.cap)
                if not await cb.check():
                    logger.error("🛑 %s aborted after repeated provider failures", label)
                    stop["abort"] = True
                    return
                await asyncio.sleep(sleep_s)

    await asyncio.gather(*[worker() for _ in range(workers)])
    logger.info("✅ %s done: ok=%d fail=%d", label, progress["ok"], progress["fail"])
    if budget.exhausted():
        logger.warning("🛑 Budget exhausted during %s", label)
        return False
    return not stop["abort"]


async def phase_history(svc: BrsApiSyncService, session_factory, budget: Budget, cb: CircuitBreaker,
                        symbols: list[str], which: set[str] | None = None,
                        candle_count: int | None = None,
                        candles_skip_fresh_since: str | None = None,
                        session=None) -> bool:
    """Run selected per-symbol history endpoints.

    which: subset of {"price", "candles", "reallegal"} (None/empty = all).
    candle_count: optional bar limit for the candlestick endpoint.
    candles_skip_fresh_since: skip candlestick sync for symbols that already
        have an adjusted (type=3) candle at/after this date (resume support).
    """
    endpoints: list[tuple[str, object]] = []
    want = which or {"price", "candles", "reallegal"}

    candle_symbols = symbols
    if "candles" in want and candles_skip_fresh_since and session is not None:
        from datetime import date as _date
        y, m, d = (int(p) for p in candles_skip_fresh_since.split("-"))
        since = _date(y, m, d)  # asyncpg DATE columns need a date object
        fresh = await session.execute(text(
            "SELECT DISTINCT symbol FROM brsapi_candlesticks "
            "WHERE candle_type = '3' AND gregorian_date >= :since"),
            {"since": since})
        fresh_set = {row[0] for row in fresh}
        candle_symbols = [s for s in symbols if s not in fresh_set]
        logger.info("Candlestick resume: %d/%d symbols already fresh since %s → %d to fetch",
                    len(fresh_set), len(symbols), candles_skip_fresh_since, len(candle_symbols))

    if "price" in want:
        endpoints.append(("HistoryPrice", lambda sess, s: svc.sync_history_price(sess, symbol=s)))
    if "candles" in want:
        endpoints.append(("Candlestick(3)", lambda sess, s: svc.sync_candlesticks(
            sess, symbol=s, candle_type="3",
            count=candle_count if candle_count and candle_count > 0 else None)))
    if "reallegal" in want:
        endpoints.append(("HistoryRealLegal", lambda sess, s: svc.sync_history_real_legal(sess, symbol=s)))

    for label, factory in endpoints:
        use_symbols = candle_symbols if label.startswith("Candlestick") else symbols
        if budget.exhausted():
            logger.warning("🛑 Budget exhausted before %s", label)
            return False
        if not await _run_per_symbol(svc, session_factory, budget, cb, use_symbols, label, factory):
            return False
    return True


async def phase_nav(svc: BrsApiSyncService, session, budget: Budget) -> bool:
    """NAV for fund symbols — service skips symbols already synced today."""
    logger.info("▶ NAV (funds) — starting (budget %d/%d)", budget.used, budget.cap)
    t0 = time.monotonic()

    consumed_before = budget.used
    original_sync = svc.sync

    async def counting_sync(*args, **kwargs):
        report = await original_sync(*args, **kwargs)
        budget.consume(report)
        return report

    svc.sync = counting_sync  # type: ignore[method-assign]
    try:
        report = await svc.sync_nav_all(session)
    finally:
        svc.sync = original_sync  # type: ignore[method-assign]
    await session.commit()
    logger.info("✅ NAV done: %s (%d items, +%d requests, %.1f min)",
                "OK" if report.success else f"FAIL({report.error})",
                report.items_count, budget.used - consumed_before,
                (time.monotonic() - t0) / 60)
    return report.success or report.skipped


async def phase_extra(svc: BrsApiSyncService, session_factory, budget: Budget, cb: CircuitBreaker,
                      symbols: list[str], tx_symbols: int) -> None:
    """Snapshot-style tables (latest state) — most liquid symbols first so a
    budget exhaustion late in the phase hurts the least."""
    if budget.remaining > 3:
        await _run_per_symbol(svc, session_factory, budget, cb, symbols, "Shareholder",
                              lambda sess, s: svc.sync_shareholders(sess, symbol=s))
    if budget.remaining > 3:
        await _run_per_symbol(svc, session_factory, budget, cb, symbols, "SymbolDetail",
                              lambda sess, s: svc.sync_symbol_detail(sess, symbol=s))
    if tx_symbols > 0 and budget.remaining > 3:
        today_iso = date.today().isoformat()
        subset = symbols[:tx_symbols]
        await _run_per_symbol(svc, session_factory, budget, cb, subset, "Transactions(today)",
                              lambda sess, s: svc.sync_transactions(sess, symbol=s, date=today_iso))


async def phase_quotes(session) -> None:
    """Bridge latest snapshots → legacy `quotes` table (same logic as SyncSnapshotsToQuotesJob)."""
    from jobs.definitions.sync_jobs import SyncSnapshotsToQuotesJob

    logger.info("▶ Quotes bridge (snapshots → quotes)")
    try:
        job = SyncSnapshotsToQuotesJob()
        result = await job.execute(None)  # type: ignore[arg-type]
        data = getattr(result, "data", None) or {}
        ok = getattr(result, "success", None)
        logger.info("✅ Quotes bridge: success=%s %s", ok, data)
    except Exception:
        logger.exception("Quotes bridge failed")


# ── Orchestration ────────────────────────────────────────────────────────────
async def _run_steps(svc, session, budget, cb, steps) -> bool:
    for label, call in steps:
        if budget.exhausted():
            logger.warning("🛑 Budget exhausted before %s", label)
            return False
        try:
            report = await call()
        except Exception as exc:
            logger.exception("Bulk step %s raised", label)
            report = SyncReport(endpoint=label, success=False, outcome="exception", error=str(exc), duration_ms=0)
        budget.consume(report)
        cb.record(report)
        logger.info("   %s: %s [budget %d/%d]", label, _describe(report), budget.used, budget.cap)
        await asyncio.sleep(0.5)
    await session.commit()
    return True


async def main() -> None:
    parser = argparse.ArgumentParser(description="Update all tables to today (budget-aware)")
    parser.add_argument("--phases", default="bulk,gold_pro,history,nav,extra,quotes",
                        help="comma list: bulk,gold_pro,history,nav,extra,quotes")
    parser.add_argument("--budget", type=int, default=None,
                        help="request cap for this run (default: daily limit − last-24h usage − safety)")
    parser.add_argument("--max-symbols", type=int, default=None, help="limit symbol universe (testing)")
    parser.add_argument("--tx-symbols", type=int, default=300, help="symbols for today's intraday trades")
    parser.add_argument("--workers", type=int, default=3, help="concurrent per-symbol workers")
    parser.add_argument("--candle-count", type=int, default=None,
                        help="limit candlestick bars per symbol (0/full = API default)")
    parser.add_argument("--candles-since", type=str, default=None,
                        help="resume: skip candlestick symbols already fresh since this gregorian date")
    parser.add_argument("--log-file", type=str, default=None)
    args = parser.parse_args()
    global WORKERS
    WORKERS = max(1, args.workers)

    root = getLogger()
    root.setLevel(INFO)
    fmt = Formatter("%(asctime)s | %(levelname)-7s | %(message)s", datefmt="%H:%M:%S")
    console = StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    root.addHandler(console)
    if args.log_file:
        Path(args.log_file).parent.mkdir(parents=True, exist_ok=True)
        fh = FileHandler(args.log_file, mode="w", encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
        logger.info("Logging to %s", args.log_file)

    phases = {p.strip() for p in args.phases.split(",") if p.strip()}

    logger.info("=" * 60)
    logger.info("🚀 Update All Tables To Today — %s", date.today().isoformat())
    logger.info("   Phases: %s", sorted(phases))
    logger.info("=" * 60)

    import core.database as db

    await db.init_database()
    assert db.async_session_factory is not None
    async with db.async_session_factory() as session:
        baseline = await baseline_usage_last_24h(session)
        safety = 200
        daily = resolve_provider_daily_limit()
        if args.budget is not None and args.budget > daily:
            raise ValueError(f"--budget cannot exceed the configured daily limit ({daily})")
        cap = args.budget if args.budget else max(0, daily - baseline - safety)
        budget = Budget(cap)
        cb = CircuitBreaker()
        logger.info("Daily limit %d − last-24h usage %d − safety %d → this run cap: %d requests",
                    daily, baseline, safety, cap)

        client = await get_client()
        svc = BrsApiSyncService(client=client)
        t0 = time.monotonic()

        if "bulk" in phases and not budget.exhausted():
            await phase_bulk(svc, session, budget, cb)

        if "gold_pro" in phases and not budget.exhausted():
            await phase_gold_pro(svc, session, budget, cb)

        symbols: list[str] = []
        history_phases = phases & {"history", "price", "candles", "reallegal"}
        if history_phases:
            symbols = await get_symbols(session, limit=args.max_symbols)
            logger.info("Symbol universe (history): %d symbols", len(symbols))

        if history_phases and symbols and not budget.exhausted():
            which = None if "history" in phases else history_phases
            await phase_history(svc, db.async_session_factory, budget, cb, symbols,
                                which=which,
                                candle_count=args.candle_count,
                                candles_skip_fresh_since=args.candles_since,
                                session=session)

        if "nav" in phases and not budget.exhausted():
            with contextlib.suppress(Exception):
                await phase_nav(svc, session, budget)

        if "extra" in phases and not budget.exhausted():
            with contextlib.suppress(Exception):
                liquid = await get_symbols_by_liquidity(session, limit=args.max_symbols)
                logger.info("Symbol universe (extra, by liquidity): %d symbols", len(liquid))
                await phase_extra(svc, db.async_session_factory, budget, cb, liquid, args.tx_symbols)

        if "quotes" in phases:
            with contextlib.suppress(Exception):
                await phase_quotes(session)

        elapsed = time.monotonic() - t0
        logger.info("=" * 60)
        logger.info("🏁 DONE in %.1f min | requests used: %d (remaining %d)",
                    elapsed / 60, budget.used, budget.remaining)
        logger.info("=" * 60)

    await client.stop()


if __name__ == "__main__":
    asyncio.run(main())
