from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from core.logging import get_logger
from jobs.base_job import BaseJob
from jobs.job_context import JobContext
from jobs.job_result import JobResult

logger = get_logger(__name__)

# Number of recent daily closes fetched for RSI computation.
RSI_LOOKBACK = 30
# Three normal five-minute source polls before a quote is unsafe to alert on.
MAX_ALERT_QUOTE_AGE = timedelta(minutes=15)


def _normalise_alert_market(value: str | None) -> str:
    """Map UI market labels to the data source used by the alert sweep."""
    normalized = (value or "").strip().lower()
    return "commodity" if normalized in {"commodity", "commodities"} else "stock"


def _alert_instrument_session_open(
    symbol: str,
    *,
    market: str,
    now: datetime,
    equity_market_open: bool | None,
    fund_symbols: set[str],
    fund_sessions: Mapping[str, Any],
) -> bool:
    """Resolve the session for one alert instrument.

    The legacy alert market label ``stock`` is intentionally not treated as a
    single clock: TSETMC stock snapshots also contain ETFs and fixed-income
    funds. Unknown session state is rejected rather than evaluated against a
    stale closing snapshot.
    """
    if market.lower() != "stock":
        return True
    if symbol in fund_symbols:
        from brsapi.fund_nav_schedule import is_fund_nav_open

        try:
            return is_fund_nav_open(
                now,
                symbol=symbol,
                sessions=fund_sessions,
            )
        except Exception:  # noqa: BLE001 — unknown fund session fails closed
            logger.warning("Alert session resolution failed for %s", symbol, exc_info=True)
            return False
    return equity_market_open is True


class EvaluateAlertsJob(BaseJob):
    """Evaluate all enabled alerts against the latest market data.

    For each unique symbol with at least one enabled alert:
      * loads the latest TSETMC snapshot (price_last, trade_volume) for
        stock-backed markets,
      * loads the latest BrsApi commodity price for global commodity alerts,
      * loads the last N daily closes for RSI / SMA-cross computation,
      * calls AlertService.evaluate_and_trigger() only for the fields that
        symbol actually has alerts on.

    Alerts are matched by symbol (the frontend form stores symbol only), so a
    data point that evaluates to a triggered condition is persisted to
    alert_history and increments triggered_count.

    Symbols whose alerts cannot be evaluated (e.g. no live snapshot today, or
    not enough history for RSI/SMA) are counted in ``skipped`` so the operator
    can see why some alerts are not firing.
    """

    async def execute(self, context: JobContext) -> JobResult:
        from sqlalchemy import func, select, text

        from brsapi.fund_nav_schedule import load_fund_nav_sessions
        from core.database import async_session_factory
        from jobs.market_hours import _now_tehran, tehran_market_open_for_decision
        from models.alert import AlertModel
        from services.alert_service import AlertService, _normalize_field

        # Read the clock once, but do not stop the whole pass on an equity
        # close: an alerted fixed-income fund may have an afternoon session.
        try:
            now_tehran = _now_tehran()
            equity_market_open = tehran_market_open_for_decision(now_tehran)
        except Exception:  # noqa: BLE001 — unknown clock must block evaluation
            logger.warning("Alert market-hours check failed; evaluation is skipped", exc_info=True)
            return JobResult.skipped_result(
                job_name=self._name,
                reason="market session unavailable — alert evaluation is fail-closed",
            )
        if equity_market_open is None:
            from core.metrics import inc_alert_job_evaluation

            inc_alert_job_evaluation(self._name, "skipped_market_closed")
            return JobResult.skipped_result(
                job_name=self._name,
                reason="market session unavailable — alert evaluation is fail-closed",
            )
        try:
            fund_sessions = load_fund_nav_sessions()
        except ValueError as exc:
            logger.error("Alert evaluation disabled by invalid fund session config: %s", exc)
            return JobResult.failure(str(exc), job_name=self._name)

        if async_session_factory is None:
            return JobResult.failure("Database not available", job_name=self._name)

        try:
            from services.stock_assistant_service import TechnicalIndicators

            async with async_session_factory() as session:
                # ── 1. Load all enabled alerts once (no N+1 re-querying) ──
                alert_rows = (await session.execute(
                    select(AlertModel).where(
                        AlertModel.enabled,
                        AlertModel.symbol.is_not(None),
                        AlertModel.symbol != "",
                    )
                )).scalars().all()

                # group alerts by symbol → set of normalized condition fields
                symbols_needed: dict[str, set[str]] = {}
                markets_needed: dict[str, set[str]] = {}
                bound_ids: dict[tuple[str, str], set[str]] = {}
                for a in alert_rows:
                    symbol = (a.symbol or "").strip()
                    if not symbol:
                        continue
                    try:
                        cond = a.condition if isinstance(a.condition, dict) else (
                            json.loads(a.condition) if a.condition else {}
                        )
                        field = _normalize_field(str(cond.get("field", "price")))
                    except Exception:
                        field = "price"
                    symbols_needed.setdefault(symbol, set()).add(field)
                    market = _normalise_alert_market(a.market)
                    markets_needed.setdefault(symbol, set()).add(market)
                    if identity := getattr(a, "instrument_id", None):
                        bound_ids.setdefault((symbol, market), set()).add(str(identity))

                symbols = list(symbols_needed)
                if not symbols:
                    return JobResult.success_result(
                        job_name=self._name,
                        data={"evaluated": 0, "triggered": 0, "skipped": 0, "message": "No enabled alerts"},
                    )

                # Resolve fund identity from the newest provider snapshot and
                # the symbol-detail fallback. This keeps the alert decision
                # server-side and avoids trusting a client-supplied market
                # label for a legacy alert row.
                stock_symbols = {
                    symbol
                    for symbol, markets in markets_needed.items()
                    if "stock" in markets
                }
                fund_symbols: set[str] = set()
                if stock_symbols:
                    try:
                        from brsapi.models.tsetmc import SymbolSnapshotModel
                        from brsapi.services.sync_service import is_fund_sector

                        latest_snapshot = (
                            select(
                                SymbolSnapshotModel.symbol,
                                func.max(SymbolSnapshotModel.id).label("max_id"),
                            )
                            .where(SymbolSnapshotModel.symbol.in_(stock_symbols))
                            .group_by(SymbolSnapshotModel.symbol)
                            .subquery()
                        )
                        sector_rows = await session.execute(
                            select(
                                SymbolSnapshotModel.symbol,
                                SymbolSnapshotModel.sector,
                            ).join(
                                latest_snapshot,
                                SymbolSnapshotModel.id == latest_snapshot.c.max_id,
                            )
                        )
                        for row in sector_rows.fetchall():
                            if is_fund_sector(row[1]):
                                fund_symbols.add(row[0])

                        from brsapi.models.tsetmc import SymbolDetailModel

                        detail_rows = await session.execute(
                            select(
                                SymbolDetailModel.symbol,
                                SymbolDetailModel.sector,
                                SymbolDetailModel.sub_sector,
                            ).where(SymbolDetailModel.symbol.in_(stock_symbols))
                        )
                        for row in detail_rows.fetchall():
                            if is_fund_sector(row[1]) or is_fund_sector(row[2]):
                                fund_symbols.add(row[0])

                        # The type-1 TSETMC universe is not an equity-only
                        # universe.  A canonical fund row remains authoritative
                        # even when the provider sector is labelled ``سهامی``
                        # (a common case for fixed-income ETFs).
                        from models.fund import FundModel

                        fund_rows = await session.execute(
                            select(FundModel.symbol).where(
                                FundModel.symbol.in_(stock_symbols),
                            )
                        )
                        fund_symbols.update(
                            str(row[0]).strip() for row in fund_rows if row[0]
                        )
                    except Exception as exc:  # noqa: BLE001 — unknown identity fails closed outside equity hours
                        logger.warning("Alert fund classification unavailable: %s", exc)

                # Do not fire on a cached morning quote late in the same day
                # or a future timestamp from a clock-skewed producer.
                now_utc = now_tehran.astimezone(UTC)
                quote_cutoff = now_utc - MAX_ALERT_QUOTE_AGE
                snap_rows = await session.execute(
                    text(
                        """
                        SELECT DISTINCT ON (s.symbol, COALESCE(s.instrument_id, ''))
                            s.symbol, s.price_last, s.trade_volume, s.instrument_id
                        FROM brsapi_symbol_snapshots s
                        WHERE s.symbol = ANY(:symbols)
                          AND s.fetched_at BETWEEN :quote_cutoff AND :now_utc
                        ORDER BY s.symbol, COALESCE(s.instrument_id, ''), s.fetched_at DESC, s.id DESC
                        """
                    ),
                    {"symbols": sorted(stock_symbols), "quote_cutoff": quote_cutoff, "now_utc": now_utc},
                )
                symbol_set = set(symbols)
                snapshots: dict[str, dict[str, tuple[float | None, float | None]]] = {}
                for row in snap_rows.fetchall():
                    if row.symbol in symbol_set:
                        snapshots.setdefault(row.symbol, {}).setdefault(
                            row.instrument_id or "", (row.price_last, row.trade_volume)
                        )

                svc = AlertService(session, queue_threshold_notifications=True)
                evaluated = 0
                triggered_total = 0
                skipped: dict[str, int] = {}

                for symbol in symbols:
                    fields = symbols_needed[symbol]
                    markets = markets_needed[symbol]
                    if "stock" not in markets:
                        continue
                    if not _alert_instrument_session_open(
                        symbol,
                        market="stock",
                        now=now_tehran,
                        equity_market_open=equity_market_open,
                        fund_symbols=fund_symbols,
                        fund_sessions=fund_sessions,
                    ):
                        skipped[symbol] = skipped.get(symbol, 0) + 1
                        logger.info("Alert skip %s: instrument session is closed", symbol)
                        continue
                    quotes_by_id = snapshots.get(symbol, {})
                    known_ids = set(quotes_by_id) | bound_ids.get((symbol, "stock"), set())
                    ambiguous = len(known_ids) > 1
                    if not quotes_by_id or (ambiguous and not equity_market_open):
                        skipped[symbol] = skipped.get(symbol, 0) + 1
                        # The fund-session calendar is keyed by display name;
                        # it must not open another same-name instrument.
                        continue
                    for instrument_id, (price, volume) in quotes_by_id.items():
                        if not instrument_id and ambiguous:
                            continue
                        scope = {"market": "stock"}
                        if ambiguous:
                            scope["allow_symbol_fallback"] = False

                        # No live price today → cannot evaluate price-based alerts.
                        if price is None or price <= 0:
                            skipped[symbol] = 1
                            logger.info("Alert skip %s: no fresh stock snapshot", symbol)
                            continue

                        evaluated += 1

                        if "price" in fields:
                            trig = await svc.evaluate_and_trigger(instrument_id, symbol, "price", float(price), **scope)
                            triggered_total += len(trig)

                        if "volume" in fields and volume is not None and volume > 0:
                            trig = await svc.evaluate_and_trigger(instrument_id, symbol, "volume", float(volume), **scope)
                            triggered_total += len(trig)

                        # RSI / SMA-cross alerts need daily close history.
                        needs_history = bool(fields & {"rsi", "sma_cross_above", "sma_cross_below"})
                        closes: list[float] = []
                        if needs_history:
                            closes_res = await session.execute(text(
                                """
                                SELECT price_close
                                FROM quotes
                                WHERE symbol = :sym AND price_close > 0
                                  AND COALESCE(instrument_id, '') = :instrument_id
                                ORDER BY date DESC
                                LIMIT :limit
                                """
                            ), {"sym": symbol, "instrument_id": instrument_id, "limit": RSI_LOOKBACK})
                            closes = [float(r[0]) for r in closes_res.fetchall()]

                        if "rsi" in fields:
                            if len(closes) >= 15:
                                closes_reversed = list(reversed(closes))
                                rsi_series = TechnicalIndicators.rsi(closes_reversed, 14)
                                if rsi_series:
                                    trig = await svc.evaluate_and_trigger(instrument_id, symbol, "rsi", float(rsi_series[-1]), **scope)
                                    triggered_total += len(trig)
                                else:
                                    skipped[symbol] = skipped.get(symbol, 0) + 1
                            else:
                                skipped[symbol] = skipped.get(symbol, 0) + 1
                                logger.info(
                                    "Alert skip %s: only %d closes for RSI (need 15)",
                                    symbol, len(closes),
                                )

                        if "sma_cross_above" in fields or "sma_cross_below" in fields:
                            if len(closes) >= 21:
                                chrono = list(reversed(closes))
                                price_now = chrono[-1]
                                price_prev = chrono[-2]
                                sma_now = sum(chrono[-20:]) / 20
                                sma_prev = sum(chrono[-21:-1]) / 20
                                crossed_above = 1.0 if (price_prev <= sma_prev and price_now > sma_now) else 0.0
                                crossed_below = 1.0 if (price_prev >= sma_prev and price_now < sma_now) else 0.0
                                if "sma_cross_above" in fields:
                                    trig = await svc.evaluate_and_trigger(instrument_id, symbol, "sma_cross_above", crossed_above, **scope)
                                    triggered_total += len(trig)
                                if "sma_cross_below" in fields:
                                    trig = await svc.evaluate_and_trigger(instrument_id, symbol, "sma_cross_below", crossed_below, **scope)
                                    triggered_total += len(trig)
                            else:
                                skipped[symbol] = skipped.get(symbol, 0) + 1
                                logger.info(
                                    "Alert skip %s: only %d closes for SMA cross (need 21)",
                                    symbol, len(closes),
                                )

                # Global commodities are stored by the BrsApi domain models,
                # not in TSETMC's symbol snapshot table. Evaluate only the
                # price field for this source and keep stock/commodity alerts
                # isolated when symbols happen to share a name.
                commodity_symbols = {
                    symbol for symbol, markets in markets_needed.items() if "commodity" in markets
                }
                if commodity_symbols:
                    commodity_prices: dict[str, dict[str, float]] = {}
                    try:
                        from brsapi.models import CommodityPriceModel

                        commodity_rows = await session.execute(
                            select(CommodityPriceModel.symbol, CommodityPriceModel.price, CommodityPriceModel.instrument_id)
                            .where(
                                CommodityPriceModel.symbol.in_(commodity_symbols),
                                CommodityPriceModel.price > 0,
                                # Provider observation time, rather than a
                                # recent import timestamp on an old quote.
                                CommodityPriceModel.time_unix.between(
                                    int(quote_cutoff.timestamp()), int(now_utc.timestamp()),
                                ),
                            )
                            .order_by(
                                CommodityPriceModel.time_unix.desc().nullslast(),
                                CommodityPriceModel.id.desc(),
                            )
                        )
                        for row in commodity_rows.fetchall():
                            commodity_prices.setdefault(row.symbol, {}).setdefault(
                                row.instrument_id or "", float(row.price)
                            )
                    except Exception as exc:  # noqa: BLE001 — stock alerts remain evaluable
                        logger.warning("Commodity alert source unavailable: %s", exc)

                    for symbol in commodity_symbols:
                        quotes_by_id = commodity_prices.get(symbol, {})
                        if not quotes_by_id:
                            skipped[symbol] = skipped.get(symbol, 0) + 1
                            logger.info("Alert skip %s: no fresh commodity price snapshot", symbol)
                            continue
                        if "price" not in symbols_needed[symbol]:
                            skipped[symbol] = skipped.get(symbol, 0) + 1
                            logger.info("Alert skip %s: commodity field is not price", symbol)
                            continue
                        known_ids = set(quotes_by_id) | bound_ids.get((symbol, "commodity"), set())
                        ambiguous = len(known_ids) > 1
                        for instrument_id, price in quotes_by_id.items():
                            if not instrument_id and ambiguous:
                                continue
                            scope = {"market": "commodity"}
                            if ambiguous:
                                scope["allow_symbol_fallback"] = False
                            evaluated += 1
                            trig = await svc.evaluate_and_trigger(instrument_id, symbol, "price", price, **scope)
                            triggered_total += len(trig)

                await session.commit()

            return JobResult.success_result(
                job_name=self._name,
                data={
                    "evaluated": evaluated,
                    "triggered": triggered_total,
                    "skipped": len(skipped),
                    "skipped_symbols": skipped,
                    "correlation_id": context.correlation_id,
                },
            )
        except Exception as e:
            logger.exception("EvaluateAlertsJob failed")
            return JobResult.failure(str(e), job_name=self._name)


class MonitorAlertInstrumentsJob(BaseJob):
    """Analyse every instrument that is active in Alerts and deliver pending notifications.

    * Monitors with a confirmed position are analysed first (risk before ideas).
    * Each monitor runs in its own transaction and is row-locked (SKIP LOCKED), so one
      failing or slow instrument never blocks the others and concurrent runs cannot
      analyse the same monitor twice.
    * Market-wide inputs (breadth/regime) are loaded once per pass and shared.
    * A time budget bounds the pass; anything not reached is reported as ``deferred``
      (degraded cadence is disclosed, never hidden) and picked up by the next run.
    * Reads stored data only — it never calls the data provider.
    """

    #: Seconds one pass may spend analysing before deferring the rest to the next run.
    TIME_BUDGET_SECONDS = 90.0

    async def execute(self, context: JobContext) -> JobResult:
        import time

        from core.database import async_session_factory
        from jobs.market_hours import tehran_market_open_for_decision
        from services.alert_engine import data as engine_data
        from services.alert_engine import notifier
        from services.alert_engine.engine import AlertEngine
        from services.alert_engine.settings import FreshnessPolicy

        if async_session_factory is None:
            return JobResult.failure("Database not available", job_name=self._name)

        started = time.monotonic()
        stats = {"monitors": 0, "analyzed": 0, "unchanged": 0, "skipped_locked": 0,
                 "skipped_inactive_or_scope": 0, "errors": 0, "deferred": 0}
        try:
            from services.alert_engine.focus_refresh import refresh_priority_cycle

            try:
                stats["priority_refresh"] = await refresh_priority_cycle(async_session_factory)
            except Exception:  # no provider or registry failure may skip alert evaluation
                logger.exception("Priority refresh failed; evaluating previously stored data")
                stats["priority_refresh"] = {"failed": True}
            async with async_session_factory() as session:
                ids = await AlertEngine(session).active_monitor_ids()
                market = None
                if ids:
                    market = await engine_data.load_market(session, FreshnessPolicy(), datetime.now(UTC), tehran_market_open_for_decision())
                await session.rollback()
            stats["monitors"] = len(ids)

            for index, (monitor_id, _has_position) in enumerate(ids):
                if time.monotonic() - started > self.TIME_BUDGET_SECONDS:
                    stats["deferred"] = len(ids) - index
                    logger.warning("MonitorAlertInstrumentsJob: time budget hit, %d monitors deferred", stats["deferred"])
                    break
                try:
                    async with async_session_factory() as session:
                        scoped = await AlertEngine.for_active_monitor(session, monitor_id)
                        if scoped is None:
                            stats["skipped_inactive_or_scope"] += 1
                            continue
                        engine, _, _ = scoped
                        result = await engine.analyze(monitor_id, market=market)
                        await session.commit()
                    if result is None:
                        stats["skipped_locked"] += 1
                    elif result.get("state") == "error":
                        stats["errors"] += 1
                    elif result.get("unchanged"):
                        stats["unchanged"] += 1
                    else:
                        stats["analyzed"] += 1
                except Exception:  # noqa: BLE001 — isolate one instrument's failure
                    stats["errors"] += 1
                    logger.exception("MonitorAlertInstrumentsJob: monitor %s failed", monitor_id)

            stats["telegram"] = await notifier.drain_pending_durable(
                async_session_factory, now=datetime.now(UTC), max_attempts=5, limit=50
            )
            stats["duration_seconds"] = round(time.monotonic() - started, 2)
            stats["correlation_id"] = context.correlation_id
            # Audit F10: the analysis pass outcome is observable in /metrics.
            from core.metrics import inc_alert_job_evaluation

            inc_alert_job_evaluation(self._name, "success")
            return JobResult.success_result(job_name=self._name, data=stats)
        except Exception as e:
            logger.exception("MonitorAlertInstrumentsJob failed")
            from core.metrics import inc_alert_job_evaluation

            inc_alert_job_evaluation(self._name, "failure")
            return JobResult.failure(str(e), job_name=self._name)
