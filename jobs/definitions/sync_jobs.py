from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from core.logging import get_logger
from jobs.base_job import BaseJob
from jobs.job_context import JobContext
from jobs.job_result import JobResult
from jobs.market_hours import is_tehran_codal_window, tehran_market_open_for_sync

logger = get_logger(__name__)


_QUOTA_SAVING_NOTE = (
    " skipped outside Tehran market hours to preserve the free BrsApi daily quota"
    " (otherwise the TSETMC endpoints answer HTTP 402 by morning)"
)
_CODAL_WINDOW_NOTE = (
    " skipped outside the Tehran office-hours window to preserve the free"
    " BrsApi daily quota (otherwise Codal answers HTTP 402 by morning)"
)


def _naive_utc(value: Any) -> datetime | None:
    """Normalize mixed legacy/provider timestamps for ``timestamp`` columns."""
    if value is None:
        return None
    parsed = value
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(parsed, datetime):
        return None
    if parsed.tzinfo is not None:
        return parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


class SyncInstrumentsJob(BaseJob):
    """Sync all TSETMC instruments/symbols via BrsApi.

    Delegates to BrsApiSyncService.sync_all_symbols() which fetches
    the full symbol list (prices, volumes, metadata) and stores them
    in the brsapi_symbol_snapshots table.
    """
    async def execute(self, context: JobContext) -> JobResult:
        if not tehran_market_open_for_sync():
            logger.info("SyncInstrumentsJob%s", _QUOTA_SAVING_NOTE)
            return JobResult.success_result(
                job_name=self._name,
                data={"skipped": True, "message": "Outside Tehran market hours"},
            )
        from brsapi.client import get_client
        from brsapi.config import BrsApiEndpoints
        from brsapi.models import SymbolSnapshotModel
        from brsapi.parsers import TsetmcParser
        from brsapi.services.sync_service import BrsApiSyncService
        from core.database import get_session

        client = await get_client()
        report = None
        items = 0
        try:
            async for session in get_session():
                service = BrsApiSyncService(client=client)
                report = await service.sync(
                    endpoint=BrsApiEndpoints.ALL_SYMBOLS,
                    parser=TsetmcParser.parse_all_symbols,
                    model_class=SymbolSnapshotModel,
                    params={"type": "1"},
                    session=session,
                )
                items = report.items_count
            # commit() fires after the async for loop completes
            if report and report.success:
                return JobResult.success_result(
                    job_name=self._name,
                    data={"synced": items, "endpoint": "ALL_SYMBOLS"},
                )
            return JobResult.failure(
                report.error if report else "Could not obtain DB session",
                job_name=self._name,
            )
        except Exception as e:
            logger.exception("SyncInstrumentsJob failed")
            return JobResult.failure(str(e), job_name=self._name)
        finally:
            pass


class SyncQuotesJob(BaseJob):
    """Sync all quotes (price/volume data) via BrsApi.

    Uses the same ALL_SYMBOLS endpoint as SyncInstrumentsJob since
    BrsApi returns price/volume/quotes in the same snapshot call.
    Also fetches indices for market-wide quote context.
    """
    async def execute(self, context: JobContext) -> JobResult:
        if not tehran_market_open_for_sync():
            logger.info("SyncQuotesJob%s", _QUOTA_SAVING_NOTE)
            return JobResult.success_result(
                job_name=self._name,
                data={"skipped": True, "message": "Outside Tehran market hours"},
            )
        from brsapi.client import get_client
        from brsapi.config import BrsApiEndpoints
        from brsapi.models import IndexValueModel, SymbolSnapshotModel
        from brsapi.parsers import TsetmcParser
        from brsapi.services.sync_service import BrsApiSyncService
        from core.database import get_session

        client = await get_client()
        try:
            symbols_count = 0
            indices_count = 0
            async for session in get_session():
                service = BrsApiSyncService(client=client)
                # Sync all symbols (includes price/volume).
                # NOTE: truncate_first MUST stay False — the brsapi_all_symbols
                # job writes to the SAME table every 2 minutes. Truncating here
                # would race with it (and with EvaluateAlertsJob reading it),
                # silently wiping snapshot data and causing alerts to skip.
                symbols_report = await service.sync(
                    endpoint=BrsApiEndpoints.ALL_SYMBOLS,
                    parser=TsetmcParser.parse_all_symbols,
                    model_class=SymbolSnapshotModel,
                    params={"type": "1"},
                    truncate_first=False,
                    session=session,
                )
                symbols_count = symbols_report.items_count
                # Also sync index values
                idx_report = await service.sync(
                    endpoint=BrsApiEndpoints.INDEX,
                    parser=TsetmcParser.parse_index,
                    model_class=IndexValueModel,
                    params={"type": "1"},
                    session=session,
                )
                indices_count = idx_report.items_count
            # commit() fires after the async for loop completes
            return JobResult.success_result(
                job_name=self._name,
                data={"symbols": symbols_count, "indices": indices_count},
            )
        except Exception as e:
            logger.exception("SyncQuotesJob failed")
            return JobResult.failure(str(e), job_name=self._name)
        finally:
            pass


class SyncCodalJob(BaseJob):
    """Sync Codal announcements via the BrsApi Codal v2 API.

    Delegates to ``BrsApiSyncService.sync_codal()`` (paginated, newest-first,
    stops at the first page already present in the DB) and then bridges the
    fresh rows into the domain ``codal_reports`` table that the /codal UI and
    the freshness monitor read.
    """
    async def execute(self, context: JobContext) -> JobResult:
        if not is_tehran_codal_window():
            logger.info("SyncCodalJob%s", _CODAL_WINDOW_NOTE)
            return JobResult.success_result(
                job_name=self._name,
                data={"skipped": True, "message": "Outside the Codal publishing window"},
            )
        from brsapi.client import get_client
        from brsapi.services.sync_service import BrsApiSyncService
        from core.database import get_session
        from services.codal_reports_bridge import sync_announcements_to_reports

        client = await get_client()
        report = None
        items = 0
        bridged = 0
        try:
            async for session in get_session():
                service = BrsApiSyncService(client=client)
                # Baseline-stop keeps this to a couple of pages; the cap is a
                # safety net so a hash/date anomaly can never walk the 32k-page
                # archive inside a scheduled run.
                report = await service.sync_codal(session=session, max_pages=10)
                items = report.items_count
                if report.success:
                    # The raw feed is current; mirror it into codal_reports so
                    # the UI is not frozen on the last Excel import.
                    bridged = await sync_announcements_to_reports(session)
            if report and report.success:
                return JobResult.success_result(
                    job_name=self._name,
                    data={
                        "synced": items,
                        "bridged": bridged,
                        "endpoint": "CODAL_ANNOUNCEMENT_V2",
                    },
                )
            return JobResult.failure(
                report.error if report else "Could not obtain DB session",
                job_name=self._name,
            )
        except Exception as e:
            logger.exception("SyncCodalJob failed")
            return JobResult.failure(str(e), job_name=self._name)
        finally:
            pass


# ── Legacy stub functions (kept for CLI/script backwards compatibility) ──


async def sync_instruments(source: str = "tsetmc") -> dict[str, Any]:
    """Deprecated stub — use SyncInstrumentsJob instead."""
    logger.info("sync_instruments is deprecated — use SyncInstrumentsJob (BaseJob class)")
    return {"status": "completed", "source": source, "count": 0}


async def sync_quotes(source: str = "tsetmc") -> dict[str, Any]:
    """Deprecated stub — use SyncQuotesJob instead."""
    logger.info("sync_quotes is deprecated — use SyncQuotesJob (BaseJob class)")
    return {"status": "completed", "source": source, "count": 0}


async def sync_codal(source: str = "codal") -> dict[str, Any]:
    """Deprecated stub — use SyncCodalJob instead."""
    logger.info("sync_codal is deprecated — use SyncCodalJob (BaseJob class)")
    return {"status": "completed", "source": source, "count": 0}


class SyncSnapshotsToQuotesJob(BaseJob):
    """Copy latest symbol snapshots from brsapi_symbol_snapshots to quotes table.

    This bridges the gap between the real-time BrsApi data pipeline and the
    legacy `quotes` table used by the frontend and backtesting engine.
    For each symbol with a snapshot, it extracts today's latest OHLCV + orderbook
    data and upserts it into the `quotes` table.
    """

    BATCH_SIZE = 500  # rows per batch commit

    async def execute(self, context: JobContext) -> JobResult:
        from sqlalchemy import text

        from core.database import async_session_factory

        if async_session_factory is None:
            return JobResult.failure("Database not available", job_name=self._name)

        async with async_session_factory() as session:
            # ── 1. Get the latest snapshot per symbol (today's data) ──
            #    The snapshots table is append-only with a fetched_at timestamp.
            #    NOTE: fetched_at is a TIMESTAMPTZ column — the cutoff MUST be a
            #    datetime/date object. asyncpg infers the parameter type from the
            #    column and raises `DataError: expected a datetime.date or
            #    datetime.datetime instance, got 'str'` when given a string.
            today = datetime.combine(datetime.now(UTC).date(), datetime.min.time(), tzinfo=UTC)
            try:
                rows = await session.execute(text("""
                    SELECT DISTINCT ON (s.symbol)
                        s.symbol,
                        s.ins_id,
                        s.price_close,
                        s.price_first,
                        s.price_max,
                        s.price_min,
                        s.price_last,
                        s.price_last_change,
                        s.price_last_change_pct,
                        s.price_yesterday,
                        s.trade_volume,
                        s.trade_value,
                        s.trade_count,
                        s.bid_price_1,
                        s.bid_volume_1,
                        s.ask_price_1,
                        s.ask_volume_1,
                        s.time,
                        s.fetched_at,
                        d.state AS market_state,
                        d.price_lowest_allowed,
                        d.price_highest_allowed,
                        d.updated_at AS market_state_fetched_at
                    FROM brsapi_symbol_snapshots s
                    LEFT JOIN LATERAL (
                        SELECT d.state, d.price_lowest_allowed, d.price_highest_allowed,
                               d.updated_at
                        FROM brsapi_symbol_details d
                        WHERE (d.symbol = s.symbol OR d.ins_id = s.ins_id)
                          AND d.updated_at IS NOT NULL
                          AND (d.updated_at AT TIME ZONE 'UTC') <= s.fetched_at
                        ORDER BY d.fetched_at DESC NULLS LAST, d.updated_at DESC NULLS LAST
                        LIMIT 1
                    ) d ON TRUE
                    WHERE s.fetched_at >= :today
                      AND s.symbol IS NOT NULL AND s.symbol != ''
                    ORDER BY s.symbol, s.fetched_at DESC
                """), {"today": today})
                snapshots = rows.fetchall()
            except Exception as e:
                logger.exception("Failed to query snapshots")
                return JobResult.failure(f"Query error: {e}", job_name=self._name)

            if not snapshots:
                logger.info("No today snapshots found to copy to quotes")
                return JobResult.success_result(
                    job_name=self._name,
                    data={"copied": 0, "skipped": 0, "message": "No today data"},
                )

            logger.info("Found %d snapshots to copy to quotes", len(snapshots))

            # ── 2. Upsert into quotes ──
            upsert_sql = text("""
                INSERT INTO quotes (
                    id, instrument_id, symbol,
                    price_close, price_open, price_high, price_low, price_last,
                    price_change, price_change_pct, price_yesterday,
                    price_first, price_max, price_min,
                    volume, value, trade_count,
                    bid_price, bid_volume, ask_price, ask_volume,
                    time, date, data_source, market_state,
                    price_lowest_allowed, price_highest_allowed,
                    execution_status, execution_status_source, execution_status_at
                ) VALUES (
                    :id, :instrument_id, :symbol,
                    :price_close, :price_open, :price_high, :price_low, :price_last,
                    :price_change, :price_change_pct, :price_yesterday,
                    :price_first, :price_max, :price_min,
                    :volume, :value, :trade_count,
                    :bid_price, :bid_volume, :ask_price, :ask_volume,
                    :time, :date, :data_source, :market_state,
                    :price_lowest_allowed, :price_highest_allowed,
                    :execution_status, :execution_status_source, :execution_status_at
                )
                ON CONFLICT (id) DO UPDATE SET
                    price_close = EXCLUDED.price_close,
                    price_last = EXCLUDED.price_last,
                    price_change = EXCLUDED.price_change,
                    price_change_pct = EXCLUDED.price_change_pct,
                    volume = EXCLUDED.volume,
                    value = EXCLUDED.value,
                    trade_count = EXCLUDED.trade_count,
                    time = EXCLUDED.time,
                    market_state = EXCLUDED.market_state,
                    price_lowest_allowed = EXCLUDED.price_lowest_allowed,
                    price_highest_allowed = EXCLUDED.price_highest_allowed,
                    execution_status = EXCLUDED.execution_status,
                    execution_status_source = EXCLUDED.execution_status_source,
                    execution_status_at = EXCLUDED.execution_status_at
            """)

            copied = 0
            skipped = 0
            batch = []

            for row in snapshots:
                # SQLAlchemy Row objects support dict-like access via _mapping
                row_dict = row._mapping
                symbol = row_dict["symbol"]
                fetched_at_raw = row_dict["fetched_at"]
                # fetched_at is a datetime object (TIMESTAMPTZ column)
                fetched_at = str(fetched_at_raw) if fetched_at_raw is not None else ""
                # Extract date from fetched_at (ISO format: "2026-07-09 09:24:15")
                if isinstance(fetched_at_raw, datetime):
                    date_str = fetched_at_raw.date().isoformat()
                else:
                    date_str = fetched_at[:10] if len(fetched_at) >= 10 else fetched_at
                record_id = f"brsapi_{symbol}_{date_str}"

                record = {
                    "id": record_id,
                    "instrument_id": row_dict["ins_id"] or "",
                    "symbol": symbol,
                    "price_close": row_dict["price_close"],
                    "price_open": row_dict["price_first"],
                    "price_high": row_dict["price_max"],
                    "price_low": row_dict["price_min"],
                    "price_last": row_dict["price_last"],
                    "price_change": row_dict["price_last_change"],
                    "price_change_pct": row_dict["price_last_change_pct"],
                    "price_yesterday": row_dict["price_yesterday"],
                    "price_first": row_dict["price_first"],
                    "price_max": row_dict["price_max"],
                    "price_min": row_dict["price_min"],
                    "volume": row_dict["trade_volume"],
                    "value": row_dict["trade_value"],
                    "trade_count": row_dict["trade_count"],
                    "bid_price": row_dict["bid_price_1"],
                    "bid_volume": row_dict["bid_volume_1"],
                    "ask_price": row_dict["ask_price_1"],
                    "ask_volume": row_dict["ask_volume_1"],
                    "time": row_dict["time"],
                    "date": date_str,
                    "data_source": "brsapi",
                }
                from services.signal_execution_status import classify_execution_status

                record["market_state"] = row_dict.get("market_state")
                record["price_lowest_allowed"] = row_dict.get("price_lowest_allowed")
                record["price_highest_allowed"] = row_dict.get("price_highest_allowed")
                record["execution_status_at"] = _naive_utc(
                    row_dict.get("market_state_fetched_at")
                )
                record["execution_status"] = classify_execution_status(
                    state=record["market_state"],
                    price=record["price_last"] or record["price_close"],
                    low_limit=record["price_lowest_allowed"],
                    high_limit=record["price_highest_allowed"],
                    bid_volume=record["bid_volume"],
                    ask_volume=record["ask_volume"],
                )
                record["execution_status_source"] = (
                    "tsetmc_symbol_detail+all_symbols_orderbook"
                    if record["market_state"]
                    else None
                )
                batch.append(record)

                if len(batch) >= self.BATCH_SIZE:
                    try:
                        await session.execute(upsert_sql, batch)
                        copied += len(batch)
                    except Exception as e:
                        logger.warning("Batch insert failed (%d rows): %s", len(batch), e)
                        skipped += len(batch)
                    batch = []

            # Final batch
            if batch:
                try:
                    await session.execute(upsert_sql, batch)
                    copied += len(batch)
                except Exception as e:
                    logger.warning("Final batch insert failed (%d rows): %s", len(batch), e)
                    skipped += len(batch)

            await session.commit()

        logger.info("Copy complete: %d copied, %d skipped", copied, skipped)
        return JobResult.success_result(
            job_name=self._name,
            data={"copied": copied, "skipped": skipped},
        )


class SyncNavAllJob(BaseJob):
    """Sync NAV for all ETF/fund symbols via BrsApi.

    Iterates through known fund symbols, fetches NAV per symbol from
    /Tsetmc/Nav.php, and stores results in brsapi_nav_records.  Rate limit
    is respected (1 req / 10s).
    """

    async def execute(self, context: JobContext) -> JobResult:
        from brsapi.client import get_client
        from brsapi.fund_nav_schedule import is_tehran_market_day
        from brsapi.services.sync_service import BrsApiSyncService
        from core.database import get_session
        from jobs.market_hours import _now_tehran

        if not is_tehran_market_day(_now_tehran()):
            return JobResult.skipped_result(
                job_name=self._name,
                reason="not a verified Tehran trading day — end-of-day NAV sweep is closed",
            )

        client = await get_client()
        report = None
        try:
            async for session in get_session():
                service = BrsApiSyncService(client=client)
                report = await service.sync_nav_all(session)
            if report is None:
                return JobResult.failure("Could not obtain DB session", job_name=self._name)

            if report.items_count == 0 and not report.error:
                if report.skipped and report.skipped_symbols:
                    logger.info(
                        "SyncNavAllJob: all %d fund symbols already have today's NAV - nothing to sync",
                        len(report.skipped_symbols),
                    )
                elif report.no_data_symbols:
                    logger.warning(
                        "SyncNavAllJob: fetched %d symbols but BrsApi returned no new NAV rows",
                        len(report.no_data_symbols),
                    )
                else:
                    logger.warning("SyncNavAllJob: no fund symbols discovered and no NAV data synced")

            return JobResult.success_result(
                job_name=self._name,
                data={
                    "success": report.success,
                    "items_count": report.items_count,
                    "duration_ms": report.duration_ms,
                    "error": report.error,
                    "failed_symbols": report.failed_symbols,
                    "skipped_symbols": report.skipped_symbols,
                    "no_data_symbols": report.no_data_symbols,
                    "normalized_symbols": report.normalized_symbols,
                },
            )
        except Exception as e:
            logger.exception("SyncNavAllJob failed")
            return JobResult.failure(str(e), job_name=self._name)
        finally:
            pass


class SyncNavAlertedFundsJob(BaseJob):
    """Refresh NAV only for alerted funds during each fund's open session."""

    async def execute(self, context: JobContext) -> JobResult:
        from brsapi.client import get_client
        from brsapi.fund_nav_schedule import load_fund_nav_sessions, open_fund_symbols
        from brsapi.services.sync_service import BrsApiSyncService
        from core.database import get_session
        from jobs.market_hours import _now_tehran

        try:
            sessions = load_fund_nav_sessions()
        except ValueError as exc:
            logger.error("SyncNavAlertedFundsJob disabled by invalid session config: %s", exc)
            return JobResult.failure(str(exc), job_name=self._name)

        now = _now_tehran()
        client = await get_client()
        try:
            async for session in get_session():
                service = BrsApiSyncService(client=client)
                alerted = await service.get_alerted_fund_symbols(session)
                open_symbols = open_fund_symbols(alerted, now, sessions=sessions)
                if not open_symbols:
                    result = JobResult.skipped_result(
                        job_name=self._name,
                        reason="no alerted fund has an open NAV session",
                    )
                    result.data = {"alerted_funds": len(alerted), "open_funds": 0}
                    return result
                report = await service.sync_nav_all(
                    session,
                    symbols=open_symbols,
                    sleep_seconds=11.0,
                    force_refresh=True,
                )
            if report is None:
                return JobResult.failure("Could not obtain DB session", job_name=self._name)
            return JobResult.success_result(
                job_name=self._name,
                data={
                    "alerted_funds": len(alerted),
                    "open_funds": len(open_symbols),
                    "symbols": open_symbols,
                    "items_count": report.items_count,
                    "success": report.success,
                    "error": report.error,
                },
            )
        except Exception as exc:
            logger.exception("SyncNavAlertedFundsJob failed")
            return JobResult.failure(str(exc), job_name=self._name)


class SyncAlertedSymbolsJob(BaseJob):
    """Refresh Symbol.php details for every symbol with an active alert."""

    async def execute(self, context: JobContext) -> JobResult:
        from brsapi.client import get_client
        from brsapi.fund_nav_schedule import (
            is_fund_nav_open,
            load_fund_nav_sessions,
        )
        from brsapi.services.sync_service import BrsApiSyncService
        from core.database import get_session
        from jobs.market_hours import _now_tehran

        try:
            try:
                fund_sessions = load_fund_nav_sessions()
            except ValueError as exc:
                logger.error("SyncAlertedSymbolsJob disabled by invalid fund session config: %s", exc)
                return JobResult.failure(str(exc), job_name=self._name)

            client = await get_client()
            async for session in get_session():
                service = BrsApiSyncService(client=client)
                alerted_symbols = await service.get_alerted_symbols(session)
                if not alerted_symbols:
                    result = JobResult.skipped_result(
                        job_name=self._name,
                        reason="no active alert symbols",
                    )
                    result.data = {"skipped": True, "symbols": []}
                    return result

                # An alert backed by a fixed-income fund may remain live after
                # the ordinary equity session closes. Classify fund symbols
                # from the same server-side query used by NAV refresh, then
                # apply each instrument's own session gate.
                try:
                    alerted_funds = set(await service.get_alerted_fund_symbols(session))
                except Exception as exc:  # noqa: BLE001 — unknown classification fails closed outside TSE
                    logger.warning("Alerted fund classification unavailable: %s", exc)
                    alerted_funds = set()
                now = _now_tehran()
                equity_open = tehran_market_open_for_sync()
                symbols = [
                    symbol
                    for symbol in alerted_symbols
                    if (
                        is_fund_nav_open(
                            now,
                            symbol=symbol,
                            sessions=fund_sessions,
                        )
                        if symbol in alerted_funds
                        else equity_open
                    )
                ]
                if not symbols:
                    logger.info("SyncAlertedSymbolsJob%s", _QUOTA_SAVING_NOTE)
                    result = JobResult.skipped_result(
                        job_name=self._name,
                        reason="no alerted symbol has an open instrument session",
                    )
                    result.data = {
                        "skipped": True,
                        "symbols": [],
                        "alerted_symbols": len(alerted_symbols),
                        "alerted_funds": len(alerted_funds),
                    }
                    return result

                reports: list[tuple[str, Any, Any, Any]] = []
                for symbol in symbols:
                    detail_report: Any
                    transaction_report: Any
                    candle_report: Any
                    try:
                        detail_report = await service.sync_symbol_detail(session, symbol)
                    except Exception as exc:  # noqa: BLE001 — isolate one symbol
                        logger.exception("Alerted Symbol.php refresh failed for %s", symbol)
                        detail_report = SimpleNamespace(success=False, error=str(exc))
                    try:
                        transaction_report = await service.sync_transactions(session, symbol)
                    except Exception as exc:  # noqa: BLE001 — isolate one symbol
                        logger.exception("Alerted Transaction refresh failed for %s", symbol)
                        transaction_report = SimpleNamespace(success=False, error=str(exc))
                    try:
                        candle_report = await service.sync_candlesticks(
                            session,
                            symbol,
                            candle_type="1",
                            count=120,
                        )
                    except Exception as exc:  # noqa: BLE001 — isolate one symbol
                        logger.exception("Alerted candlestick refresh failed for %s", symbol)
                        candle_report = SimpleNamespace(success=False, error=str(exc))
                    reports.append((symbol, detail_report, transaction_report, candle_report))

                failed = [
                    symbol
                    for symbol, detail_report, transaction_report, candle_report in reports
                    if not detail_report.success
                    or not transaction_report.success
                    or not candle_report.success
                ]
                data = {
                    "skipped": False,
                    "symbols": symbols,
                    "refreshed": len(symbols) - len(failed),
                    "transaction_symbols": len(symbols) - len(failed),
                    "failed_symbols": failed,
                }
                if failed:
                    result = JobResult.failure(
                        f"Symbol.php refresh failed for {len(failed)} alert symbol(s)",
                        job_name=self._name,
                    )
                    result.data = data
                    return result
                return JobResult.success_result(job_name=self._name, data=data)
            return JobResult.failure("Could not obtain DB session", job_name=self._name)
        except Exception as exc:
            logger.exception("SyncAlertedSymbolsJob failed")
            return JobResult.failure(str(exc), job_name=self._name)


async def sync_news(source: str = "rss") -> dict[str, Any]:
    """Deprecated stub — news ingestion is now handled by NewsIngestionJob.

    Use NewsIngestionJob (scheduled by SchedulerApp) which properly uses a DB session.
    """
    from core.database import get_session
    from services.news_ingestion import NewsIngestionService

    logger.info("Running news sync via NewsIngestionService (with DB session)")
    stats: dict[str, Any] = {}
    session_obtained = False
    async for session in get_session():
        session_obtained = True
        service = NewsIngestionService(session=session)
        stats = await service.ingest(sources=[source] if source != "rss" else None, save=True, verbose=False)
        logger.info("News sync complete: fetched=%d saved=%d", stats.get("fetched", 0), stats.get("saved", 0))
    # commit() fires AFTER the async for loop completes naturally
    if not session_obtained:
        return {"status": "failed", "error": "Could not obtain DB session"}
    return {"status": "completed", **stats}
