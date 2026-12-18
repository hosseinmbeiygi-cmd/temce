"""Periodic market-sync jobs for the worker.

The executor (:class:`apps.worker.executor.PeriodicTaskExecutor`) owns the
generic safety envelope (idempotency, retries, DLQ, rate-limit); this
module wires the actual Tehran market pipelines onto it:

* :class:`QuoteSyncTask` — pushes fresh quotes into the database every
  two minutes during trading hours.
* :class:`CodalAnnouncementsTask` — runs the incremental Codal page every
  30 minutes; idempotent per (last_id) cursor.
* :class:`InstrumentSyncTask` — the once-a-day instruments refresh.

Each task is wrapped in a thin handler that captures *only* the side
effects the database already supports (upsers / inserts with a unique
key). When the executor replays a task with a matching idempotency key,
the handler short-circuits via :class:`apps.worker.idempotency` and the
downstream tables never see duplicate work — a regression that had
historically duplicated ~800 daily rows on each scheduler restart.

The handlers talk to the existing :class:`QuoteService` /
:class:`CodalService` / :class:`InstrumentService` classes; the
executor just makes sure those calls happen *exactly once* per sync
window, regardless of worker restarts or duplicate triggers.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from apps.worker.executor import PeriodicTask
from apps.worker.idempotency import make_idempotency_key
from apps.worker.rate_limiter import BucketSpec
from core.logging import get_logger

logger = get_logger(__name__)


# ── Provider rate-limit specs ──────────────────────────────
# These reflect the public quotas documented for each feed. ``capacity`` is
# the burst budget (how many concurrent calls one worker may issue before
# the limiter throttles it); ``refill_per_second`` is the long-run ceiling.

TSETMC_SPEC = BucketSpec(capacity=5, refill_per_second=1.0)
BRSAPI_SPEC = BucketSpec(capacity=2, refill_per_second=0.5)  # 1 call / 2s sustained
CODAL_SPEC = BucketSpec(capacity=3, refill_per_second=0.2)  # 1 call / 5s sustained


def _utc_window(truncate_to_minute: int = 2) -> str:
    """Stable per-tick window key so a retry of the *same* scheduled run
    produces the same idempotency key, while the next tick produces a
    different one (the periodic sync must run once per window)."""
    now = datetime.now(UTC)
    minute = (now.minute // truncate_to_minute) * truncate_to_minute
    return now.strftime("%Y%m%dT%H%M").replace(
        now.strftime("%M"), f"{minute:02d}"
    )


def _daily_window() -> str:
    return datetime.now(UTC).strftime("%Y%m%d")


# ── Handlers ────────────────────────────────────────────────


async def sync_quotes_handler(
    *,
    params: dict[str, Any],
    correlation_id: str,
) -> dict[str, Any]:
    """Push the latest TSETMC quotes into the database.

    ``params`` may carry ``symbols`` to limit the run; otherwise the handler
    pulls the active universe. Returns ``{"ingested": N, "symbols": M}``
    on success and raises on transport failures (executor retries).
    """
    from services.quote_service import QuoteService

    service = QuoteService()
    symbols = list(params.get("symbols") or [])
    count = 0
    errors: list[str] = []
    for symbol in symbols or [None]:
        try:
            result = await service.ingest_realtime(symbol, source="tsetmc")
            if getattr(result, "success", False):
                count += 1
            else:
                errors.append(f"{symbol}: {getattr(result, 'error', 'unknown')}")
        except Exception as exc:  # noqa: BLE001 — executor needs the traceback
            logger.exception(
                "quote_ingestion_failed",
                symbol=symbol,
                correlation_id=correlation_id,
            )
            errors.append(f"{symbol}: {exc}")

    if errors and count == 0:
        # Pure failure → raise so the executor retries; partial success is OK.
        raise RuntimeError(f"all quote ingestion attempts failed: {errors[:3]}")
    return {"ingested": count, "symbols": len(symbols), "errors": errors}


async def sync_codal_handler(
    *,
    params: dict[str, Any],
    correlation_id: str,
) -> dict[str, Any]:
    """Pull one page of Codal announcements and upsert by primary key.

    A retry with the same params hits ``begin`` → returns ``False`` and
    never reaches the handler again, so duplicates cannot appear.
    """
    from brsapi.client import get_client
    from brsapi.services.sync_service import BrsApiSyncService
    from core.database import get_session

    async for session in get_session():
        report = await BrsApiSyncService(client=await get_client()).sync_codal(
            session,
            backfill=bool(params.get("backfill", False)),
            start_page=int(params.get("start_page", params.get("page", 1))),
            max_pages=(int(params["max_pages"]) if params.get("max_pages") is not None else None),
            date_start=params.get("date_start"),
            date_end=params.get("date_end"),
        )
    if report is None:
        raise RuntimeError("database session unavailable for Codal sync")
    if not report.success:
        raise RuntimeError(report.error or "Codal sync failed")
    return {"inserted": int(report.items_count), "outcome": report.outcome}


async def sync_instruments_handler(
    *,
    params: dict[str, Any],
    correlation_id: str,
) -> dict[str, Any]:
    """Daily instruments upsert — keyed by Jalali date so retries collapse
    onto the same idempotency key."""
    from brsapi.client import get_client
    from brsapi.services.sync_service import BrsApiSyncService
    from core.database import get_session

    async for session in get_session():
        reports = await BrsApiSyncService(client=await get_client()).sync_all_symbols_by_types(session)
    if reports is None:
        raise RuntimeError("database session unavailable for instrument sync")
    failed = [report for report in reports if not report.success]
    if failed:
        raise RuntimeError(
            "; ".join(report.error or "instrument sync failed" for report in failed)
        )
    return {
        "inserted": sum(int(report.items_count) for report in reports),
        "types": len(reports),
        "outcome": "success",
    }


# ── Task descriptor factories ───────────────────────────────


def quote_sync_task() -> PeriodicTask:
    """QuoteSync runs every 2 minutes during Tehran market hours."""
    return PeriodicTask(
        name="MarketSync.Quotes",
        handler=sync_quotes_handler,
        rate_limit_key="tsetmc",
        rate_limit_spec=TSETMC_SPEC,
        timeout_seconds=110.0,
        idempotency_ttl=300.0,  # two-minute window only — a stale replay is wrong
    )


def codal_sync_task() -> PeriodicTask:
    return PeriodicTask(
        name="MarketSync.Codal",
        handler=sync_codal_handler,
        rate_limit_key="codal",
        rate_limit_spec=CODAL_SPEC,
        timeout_seconds=180.0,
        idempotency_ttl=900.0,  # 15 min: matches the scheduler cadence
    )


def instrument_sync_task() -> PeriodicTask:
    return PeriodicTask(
        name="MarketSync.Instruments",
        handler=sync_instruments_handler,
        rate_limit_key="tsetmc",
        rate_limit_spec=TSETMC_SPEC,
        timeout_seconds=600.0,
        idempotency_ttl=86_400.0,  # whole-day replay window
    )


# ── Periodic registration helper ───────────────────────────


def register_default_market_sync_tasks(
    registry: Any,
    *,
    quote_window_minutes: int = 2,
    codal_window_minutes: int = 30,
    instrument_window: str = "daily",
) -> list[PeriodicTask]:
    """Register the three core sync tasks on *registry* with idempotency
    keys already baked into the parameters.

    Used by the APScheduler ``SchedulerApp`` to emit one shot per period.
    Each call here goes through the executor; idempotency keys are stable
    per window so duplicate triggers within a window collapse to a single
    downstream execution.
    """
    tasks = [
        quote_sync_task(),
        codal_sync_task(),
        instrument_sync_task(),
    ]
    for task in tasks:
        registry[task.name] = task
    logger.info(
        "market_sync_registered",
        count=len(tasks),
        quote_window_minutes=quote_window_minutes,
        codal_window_minutes=codal_window_minutes,
        instrument_window=instrument_window,
    )
    return tasks


def make_windowed_params(task: PeriodicTask, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Inject a stable window into *params* so the idempotency key is
    deterministic across duplicate triggers of the same scheduled tick.
    """
    merged = dict(params or {})
    if "match_quotes" in task.name.lower() or "market.quotes" in task.name.lower():
        merged.setdefault("_window", _utc_window(2))
    elif "codal" in task.name.lower():
        merged.setdefault("_window", _utc_window(30))
    else:
        merged.setdefault("_window", _daily_window())
    return merged


__all__ = [
    "BRSAPI_SPEC",
    "CODAL_SPEC",
    "TSETMC_SPEC",
    "codal_sync_task",
    "instrument_sync_task",
    "quote_sync_task",
    "make_windowed_params",
    "register_default_market_sync_tasks",
]


# Re-exported convenience so callers can compute the same key the executor will.
_ = make_idempotency_key
