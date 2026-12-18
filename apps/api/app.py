from __future__ import annotations

import asyncio
import copy
import os
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator, Coroutine, Sequence
from contextlib import asynccontextmanager, suppress
from typing import Any

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse, RedirectResponse

from apps.api.dependencies import require_roles
from apps.api.error_handlers import register_error_handlers
from apps.api.metrics import MetricsMiddleware, get_prometheus_exporter
from apps.api.middleware import (
    CSRFMiddleware,
    InputSanitizationMiddleware,
    LoggingMiddleware,
    RateLimitMiddleware,
    RequestContextMiddleware,
    SecurityMiddleware,
    TimingMiddleware,
)
from apps.api.openapi_security import install_openapi_security
from apps.api.router import Router
from core.cache import get_cache
from core.config import settings, should_start_embedded_scheduler
from core.database import close_database, get_session, init_database
from core.logging import get_logger, setup_logging
from core.shared_state import RedisStateDocument, state_transaction
from ml.models import register_all_models

# Fail fast: GoldDesk API-token hashing has no default salt. Importing this
# module raises RuntimeError when GOLD_API_TOKEN_SALT is unset, so the API
# process refuses to boot instead of failing on the first token request.
from src.gold_desk.api_token import SALT as _GOLD_TOKEN_SALT  # noqa: F401

# DOM-11 — GoldDesk deployment boundary:
# src/gold_desk/ is mounted INSIDE this monolith (apps/api), not as a
# standalone service. It is exposed on two URL surfaces with different auth:
#   /golddesk  — scoped API token (GOLD_API_TOKEN_SALT), no JWT session
#   /gold      — standard JWT user session (same token as every other route)
# apps/currency_service/ is the ONLY sub-app with its own independent
# deployment path; src/gold_desk/ is NOT independently deployable.
# Auth policy unification goal: /golddesk endpoints that touch personal data
# should eventually migrate to the JWT surface; the scoped-token surface is
# kept for the SaaS (B2B) embedding use-case where no user session exists.

# EX-16: call setup_logging() here so that any module-level logger created
# during app.py import uses the structured format from the first log call.
# Previously, setup_logging() was first called inside lifespan(), meaning
# imports that call get_logger() at module scope produced unformatted output
# during the boot sequence.  This call is idempotent (structlog.configure is
# safe to call multiple times) so the lifespan call is kept as the canonical
# "re-configure if settings changed" path.
setup_logging()

logger = get_logger(__name__)


# Every long-lived coroutine started by the API is registered here. Keeping a
# strong reference prevents silent task failures and lets lifespan cancel and
# await all work before closing Redis/DB connections.
_background_tasks: set[asyncio.Task[Any]] = set()


def _track_background_task(coro: Coroutine[Any, Any, Any], name: str) -> asyncio.Task[Any]:
    task = asyncio.create_task(coro, name=name)
    _background_tasks.add(task)

    def _done(completed: asyncio.Task[Any]) -> None:
        _background_tasks.discard(completed)
        if completed.cancelled():
            return
        try:
            error = completed.exception()
        except asyncio.CancelledError:
            return
        if error is not None:
            logger.error(
                "Background task %s failed: %s",
                name,
                error,
                exc_info=(type(error), error, error.__traceback__),
            )

    task.add_done_callback(_done)
    return task


def _should_start_embedded_scheduler() -> bool:
    """Keep heavy scheduled jobs off the API event loop by default in dev."""
    return should_start_embedded_scheduler(
        settings.environment,
        os.environ.get("DISABLE_SCHEDULER_IN_API"),
        os.environ.get("ENABLE_SCHEDULER_IN_API"),
    )


def _should_start_api_background_jobs(
    *, db_ready: bool, scheduler_enabled: bool, schema_ready: bool = True
) -> bool:
    """Start API-owned scheduled work only when this process owns scheduling."""

    return db_ready and scheduler_enabled and schema_ready


async def _stop_background_tasks() -> None:
    """Cancel and await API-owned background tasks before dependencies close."""
    tasks = list(_background_tasks)
    if not tasks:
        return
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    _background_tasks.clear()


# ── Notification callback for rate limit alerts ──


async def _rate_limit_notify(message: str) -> None:
    """Send rate limit alerts via Telegram if configured, always log."""
    logger.warning("RATE LIMIT ALERT: %s", message)
    with suppress(Exception):
        from integrations.notifications.telegram_sender import TelegramSender

        sender = TelegramSender()
        result = await sender.send(f"⚠️ <b>BrsApi Rate Limit</b>\n\n{message}")
        if not result.success:
            logger.debug("Telegram notification not sent (not configured?): %s", result.error)


# ── Orchestrator hourly cron state ──
# Redis is the source of truth (core.shared_state) so every API worker sees
# the same cron/alert state. The module dicts below are this worker's local
# mirror; every read-modify-write cycle goes through _cron_state_transaction().

_CRON_STATE_DEFAULTS: dict[str, Any] = {
    "last_run": None,
    "last_signal_count": 0,
    "last_accuracy": {},
    "last_retrain_count": 0,
    "last_error": None,
    "run_count": 0,
    "enabled": True,
}

# Alert dedup: stores timestamp (time.time()) of last alert sent per type.
# Re-alert blocked if less than 6 hours since the last alert.
ALERT_COOLDOWN_S = 6 * 3600
_ALERT_STATE_DEFAULTS: dict[str, float] = {
    "consecutive_failures": 0.0,
    "accuracy_drop": 0.0,
    "was_in_failure_streak": 0.0,  # timestamp when streak started; 0 = not in streak
    "was_accuracy_below_50": 0.0,  # timestamp when accuracy first dropped; 0 = healthy
}

_cron_state: dict[str, Any] = {**copy.deepcopy(_CRON_STATE_DEFAULTS), "history": deque(maxlen=100)}
_alert_state: dict[str, float] = dict(_ALERT_STATE_DEFAULTS)

_CRON_STATE_KEY = "orchestrator:cron_state"
_ALERT_STATE_KEY = "orchestrator:alert_state"
_STATE_LOCK_KEY = "orchestrator:state_lock"

# Distributed job locks: every worker runs the loops below, but only the
# lock owner executes a tick. The TTL is renewed by the lock heartbeat for as
# long as the job runs, and expires on its own if the worker dies.
_HOURLY_CRON_LOCK = "orchestrator:hourly_tick"
_HOURLY_CRON_LOCK_TTL = 900.0
_FUND_SYNC_LOCK = "fund:sync_cycle"
_FUND_SYNC_LOCK_TTL = 1800.0


def _cron_documents() -> tuple[RedisStateDocument, RedisStateDocument]:
    """Documents wrapping the *current* module mirrors.

    Resolved per call so the documents always point at the live dicts (tests
    replace ``_cron_state``/``_alert_state`` wholesale).
    """
    return (
        RedisStateDocument(
            _cron_state,
            key=_CRON_STATE_KEY,
            defaults=_CRON_STATE_DEFAULTS,
            history_key="history",
            history_limit=100,
        ),
        RedisStateDocument(_alert_state, key=_ALERT_STATE_KEY, defaults=_ALERT_STATE_DEFAULTS),
    )


async def _load_cron_state_from_store() -> None:
    """Hydrate ``_cron_state``/``_alert_state`` from Redis when connected.

    Multi-worker sync: every worker picks up the latest persisted state
    (e.g. a toggle made on another worker, or history appended by the cron
    process). Mutates the module dicts in place so callers keep their
    references. No-op when Redis is unavailable (worker-local fallback).
    """
    for doc in _cron_documents():
        await doc.load()


@asynccontextmanager
async def _cron_state_transaction() -> AsyncIterator[None]:
    """Atomically load → mutate → save the cron/alert state.

    Holds a Redis-backed lock, so concurrent writers on different workers
    (hourly tick, manual run, admin toggle) compose instead of clobbering
    each other. Keep the block short — no orchestrator runs inside it.
    """
    async with state_transaction(_cron_documents(), lock_key=_STATE_LOCK_KEY):
        yield


def _record_cron_run(
    *,
    success: bool,
    signals: int = 0,
    accuracy: dict[str, Any] | None = None,
    retrain_count: int = 0,
    error: str | None = None,
    source: str = "schedule",
) -> None:
    """Append one run to the shared history. Call inside the transaction."""
    from datetime import UTC, datetime

    _cron_state["last_run"] = datetime.now(UTC).isoformat()
    _cron_state["last_signal_count"] = signals
    _cron_state["last_accuracy"] = accuracy or {}
    _cron_state["last_retrain_count"] = retrain_count
    _cron_state["last_error"] = error[:500] if error else None
    _cron_state["run_count"] += 1
    entry: dict[str, Any] = {
        "run": _cron_state["run_count"],
        "timestamp": _cron_state["last_run"],
        "signals": signals,
        "accuracy": (accuracy or {}).get("overall"),  # None when not computed; avoids false in_crisis=True at 0%
        "retrain_count": retrain_count,
        "success": success,
        "source": source,
    }
    if error:
        entry["error"] = error[:200]
    _cron_state["history"].append(entry)


async def _commit_cron_run(
    *,
    success: bool,
    signals: int = 0,
    accuracy: dict[str, Any] | None = None,
    retrain_count: int = 0,
    error: str | None = None,
    source: str = "schedule",
) -> None:
    """Commit one run to shared state, then deliver any resulting alerts.

    Alert delivery happens after the transaction commits so a slow Telegram
    call can never hold the state lock.
    """
    async with _cron_state_transaction():
        _record_cron_run(
            success=success,
            signals=signals,
            accuracy=accuracy,
            retrain_count=retrain_count,
            error=error,
            source=source,
        )
        alerts = await _check_cron_alerts(send=False)
    await _dispatch_cron_alerts(alerts)


async def _send_cron_alert(title: str, message: str, icon: str = "🔴") -> None:
    """Send a cron alert via Telegram (if configured) and always log."""
    logger.warning("CRON ALERT [%s]: %s", title, message)
    with suppress(Exception):
        from integrations.notifications.telegram_sender import TelegramSender

        sender = TelegramSender()
        result = await sender.send(f"{icon} <b>Cron Alert: {title}</b>\n\n{message}")
        if not result.success:
            logger.debug("Telegram alert not sent (not configured?): %s", result.error)


def _plan_cron_alerts(now_ts: float | None = None) -> list[tuple[str, str, str]]:
    """Evaluate alert conditions and update the cooldown state.

    Returns ``(title, message, icon)`` alerts to deliver. Sending is left to
    the caller so delivery can happen outside the shared-state lock while the
    cooldown timestamps are still committed atomically with the run record.
    """
    history = list(_cron_state["history"])
    if len(history) < 3:
        return []

    import time

    now_ts = time.time() if now_ts is None else now_ts
    alerts: list[tuple[str, str, str]] = []

    latest = history[-1]
    latest_ok = latest.get("success", False)

    # ═══ 1. Three consecutive failures ═══
    last_three = history[-3:]
    all_failed = all(not h.get("success", True) for h in last_three)

    if all_failed:
        # Mark that we entered a failure streak
        if _alert_state["was_in_failure_streak"] == 0.0:
            _alert_state["was_in_failure_streak"] = now_ts

        if (now_ts - _alert_state["consecutive_failures"]) >= ALERT_COOLDOWN_S:
            errors = [h.get("error", "Unknown")[:100] for h in last_three]
            alerts.append((
                "3 شکست متوالی کرون",
                f"کرون orchestrator در ۳ اجرای متوالی شکست خورده است.\n"
                f"آخرین خطا: {errors[-1]}\n"
                f"اجراهای: {last_three[0]['run']}، {last_three[1]['run']}، {last_three[2]['run']}\n"
                f"زمان آخرین شکست: {last_three[-1].get('timestamp', '?')}",
                "🔴",
            ))
            _alert_state["consecutive_failures"] = now_ts
        return alerts  # Don't send multiple alert types in the same check

    # ── Recovery: cron succeeded after a failure streak ──
    if latest_ok and _alert_state["was_in_failure_streak"] > 0.0:
        streak_duration = now_ts - _alert_state["was_in_failure_streak"]
        alerts.append((
            "بازیابی کرون",
            f"کرون orchestrator پس از شکست‌های متوالی با موفقیت اجرا شد.\n"
            f"مدت زمان اختلال: {streak_duration / 60:.0f} دقیقه\n"
            f"شماره اجرای موفق: {latest.get('run', '?')}\n"
            f"سیگنال‌های تولیدشده: {latest.get('signals', 0)}\n"
            f"زمان بازیابی: {latest.get('timestamp', '?')}",
            "🟢",
        ))
        _alert_state["was_in_failure_streak"] = 0.0
        _alert_state["consecutive_failures"] = 0.0

    # ═══ 2. Overall accuracy dropped below 50% ═══
    if latest_ok:
        acc = latest.get("accuracy")  # None means accuracy wasn't computed this run

        if acc is not None and acc < 50:
            # Mark that accuracy is in trouble
            if _alert_state["was_accuracy_below_50"] == 0.0:
                _alert_state["was_accuracy_below_50"] = now_ts

            if (now_ts - _alert_state["accuracy_drop"]) >= ALERT_COOLDOWN_S:
                alerts.append((
                    "کاهش دقت کل به زیر ۵۰٪",
                    f"دقت کل سیگنال‌ها به {acc:.1f}٪ کاهش یافته است (زیر آستانه ۵۰٪).\n"
                    f"سیگنال‌های آخرین اجرا: {latest.get('signals', 0)}\n"
                    f"زمان اجرا: {latest.get('timestamp', '?')}\n"
                    f"بازآموزی خودکار در اجرای بعدی فعال خواهد شد.",
                    "🔴",
                ))
                _alert_state["accuracy_drop"] = now_ts

        # ── Recovery: accuracy climbed back above 50% ──
        elif acc is not None and acc >= 50 and _alert_state["was_accuracy_below_50"] > 0.0:
            alerts.append((
                "بازگشت دقت به بالای ۵۰٪",
                f"دقت کل سیگنال‌ها به {acc:.1f}٪ بازگشته است (بالای آستانه ۵۰٪).\n"
                f"شماره اجرا: {latest.get('run', '?')}\n"
                f"سیگنال‌های تولیدشده: {latest.get('signals', 0)}\n"
                f"زمان بازیابی: {latest.get('timestamp', '?')}",
                "🟢",
            ))
            _alert_state["was_accuracy_below_50"] = 0.0
            _alert_state["accuracy_drop"] = 0.0

    return alerts


async def _dispatch_cron_alerts(alerts: Sequence[tuple[str, str, str]]) -> None:
    for title, message, icon in alerts:
        await _send_cron_alert(title, message, icon=icon)


async def _check_cron_alerts(send: bool = True) -> list[tuple[str, str, str]]:
    """Check cron history for alert conditions: 3 consecutive failures or accuracy < 50%.

    Uses _alert_state timestamps for cooldown and recovery tracking. With
    ``send=False`` only the state is updated and the alerts are returned, so
    the caller can deliver them after committing shared state.
    """
    alerts = _plan_cron_alerts()
    if send:
        await _dispatch_cron_alerts(alerts)
    return alerts


async def _run_orchestrator_once() -> None:
    """Execute one orchestrator pass and commit it to shared state."""
    from services.quant_signal_orchestrator import QuantSignalOrchestrator

    orchestrator = QuantSignalOrchestrator()
    report = await orchestrator.generate(
        market_filter="all",
        timeframe_filter="all",
        min_confidence=0.35,
        limit=100,
        use_ml=True,
        use_voting=True,
        use_confidence_calibration=True,
    )

    d = report.to_dict()
    signals = d.get("signals", [])
    accuracy = d.get("accuracy", {})
    retrain = d.get("retrain", [])

    # Commit under the shared-state lock: reload, increment, append,
    # persist. Concurrent toggles on other workers are preserved.
    await _commit_cron_run(
        success=True,
        signals=len(signals),
        accuracy=accuracy,
        retrain_count=len(retrain),
    )

    logger.info(
        "Cron run complete: %d signals, %.0f%% overall accuracy, %d markets retrained",
        len(signals),
        accuracy.get("overall", 0),
        len(retrain),
    )

    if retrain:
        for rr in retrain:
            logger.info(
                "  [RETRAIN] %s: %s | %.1f%% -> %.1f%%",
                rr.get("market", "?"),
                rr.get("trigger", "?"),
                rr.get("old_accuracy_pct", 0),
                rr.get("new_accuracy_pct", 0),
            )


async def _orchestrator_hourly_cron() -> None:
    """Background task: run the quant signal orchestrator every hour.

    This closes the feedback loop:
      generate signals -> persist -> evaluate outcomes -> retrain if needed

    Every API worker starts this loop, but only the worker that wins the
    ``orchestrator:hourly_tick`` distributed lock actually runs the pass; the
    others skip the tick, so signals are generated once per hour no matter
    how many workers are deployed.
    """
    # The scheduler owns hourly work; a process restart is not a scheduled tick.
    await asyncio.sleep(3600)
    loop = asyncio.get_running_loop()

    while True:
        tick_start = loop.time()
        try:
            # Multi-worker sync: pick up toggles/history written by other
            # workers (or by the manual run-now endpoint) before this tick.
            await _load_cron_state_from_store()

            if not _cron_state["enabled"]:
                await asyncio.sleep(60)
                continue

            logger.info("=" * 50)
            logger.info("HOURLY ORCHESTRATOR CRON — run #%d", _cron_state["run_count"] + 1)
            logger.info("=" * 50)

            locker = _get_job_locker()
            if locker is None:
                logger.error("Distributed lock unavailable — running orchestrator without a tick lock")
                await _run_orchestrator_once()
            else:
                async with locker.hold(
                    _HOURLY_CRON_LOCK,
                    _distributed_owner("orch-cron"),
                    ttl=_HOURLY_CRON_LOCK_TTL,
                ) as acquired:
                    if acquired:
                        await _run_orchestrator_once()
                    else:
                        logger.info("Hourly tick already running on another worker — skipping")

        except Exception as exc:
            # Full traceback goes to the log only; shared cron state is served
            # by the status/history endpoints, so it keeps a one-line summary
            # instead of file paths and stack frames (EX-11).
            logger.exception("Hourly orchestrator cron failed")
            _error = f"{type(exc).__name__}: {exc}"
            try:
                await _commit_cron_run(success=False, error=_error)
            except Exception:
                logger.exception("Failed to commit cron failure state")

        # Wait 1 hour before next run (drift-corrected)
        elapsed = loop.time() - tick_start
        sleep_seconds = max(0, 3600 - elapsed)
        logger.debug("Cron run took %.1fs — sleeping %.1fs until next tick", elapsed, sleep_seconds)
        await asyncio.sleep(sleep_seconds)


# ── Startup background tasks ──

# Distributed-lock ownership registry for startup tasks (key → owner token).
_startup_lock_owners: dict[str, str] = {}

# Shared lock instance: the in-memory fallback keeps per-instance state, so a
# single instance must be reused by every job in this process.
_job_locker: Any | None = None  # lazy JobLocking singleton


def _get_job_locker() -> Any | None:
    global _job_locker
    if _job_locker is None:
        try:
            from jobs.locking import JobLocking

            _job_locker = JobLocking(default_ttl=600)
        except Exception:
            _job_locker = None
    return _job_locker


def _distributed_owner(prefix: str) -> str:
    """Unique lock owner for this process (host:pid + random suffix)."""
    from jobs.locking import make_owner

    return make_owner(prefix)


async def _with_startup_lock(key: str, task: str) -> bool:
    """Acquire a distributed lock for a startup DB task.

    With multiple API workers (or an API + scheduler running side by side),
    startup tasks such as the full BrsApi sync or the Decision Engine seed
    could otherwise run concurrently and race on the same tables. The lock is
    Redis-backed (auto-expiring, owner-checked via ``JobLocking``) with an
    in-memory fallback — returns ``False`` when another process already owns
    it, so the caller skips its work instead of duplicating writes.

    Returns True when the lock was acquired (caller must ``release``).
    """
    import os
    import socket
    import uuid

    locker = _get_job_locker()
    if locker is None:
        # Fail-open here means every replica runs the full BrsApi sync at once against
        # tables that have no uniqueness guard, so in production the lock being
        # unavailable is a reason not to start the work — not a reason to skip the lock.
        if settings.is_production:
            logger.error("Startup lock unavailable for %s — refusing to run unlocked", task)
            return False
        logger.warning("Startup lock unavailable for %s — single-process dev, running without lock", task)
        return True

    owner = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
    lock_key = f"startup:{key}"
    acquired = await locker.acquire(lock_key, owner, ttl=600)
    if not acquired:
        logger.info("Startup task %s skipped — another process is already running it", task)
        return False

    # Stash the owner so the caller can release this exact lock.
    _startup_lock_owners[lock_key] = owner
    return True


async def _release_startup_lock(key: str) -> None:
    locker = _get_job_locker()
    if locker is None:
        return
    lock_key = f"startup:{key}"
    owner = _startup_lock_owners.pop(lock_key, None)
    if owner:
        await locker.release(lock_key, owner)


async def _decision_engine_startup_seed() -> None:
    """Background task: auto-seed Decision Engine architecture data on API startup.

    Merges all 5 JSON files (architecture, features, services, database, api)
    into the decision_architectures table if it's empty. Non-blocking.
    Guarded by a distributed lock so multiple workers don't seed in parallel.
    """
    if not await _with_startup_lock("decision_seed", "decision-seed"):
        return
    try:
        from apps.api.endpoints.decision_engine import _auto_seed

        logger.info("Decision Engine — auto-seeding architecture data on startup...")
        session_obtained = False
        async for session in get_session():
            session_obtained = True
            await _auto_seed(session)
            logger.info("Decision Engine — startup auto-seed complete")
            break
        if not session_obtained:
            logger.warning("Decision Engine — could not obtain DB session for auto-seed")
    except Exception:
        logger.exception("Decision Engine — startup auto-seed failed")
    finally:
        await _release_startup_lock("decision_seed")


async def _run_fund_sync_cycle(
    session_factory: Any,
    fund_service_cls: Any,
    brsapi_query_cls: Any,
    fund_sync_cls: Any,
) -> None:
    """Run one fund sync pass. The caller holds the fund-sync cycle lock."""
    from services.fund_sync_service import _is_market_open

    async with session_factory() as session:
        fund_service = fund_service_cls(session=session)
        brsapi = brsapi_query_cls(session=session)
        sync_service = fund_sync_cls(fund_service=fund_service, brsapi=brsapi)

        report = await sync_service.sync_all_funds()
        logger.info(
            "Fund sync cycle: %s — next sync in %s",
            report.summary,
            "15 min (market open)" if _is_market_open() else "~24h (market closed)",
        )

        # Log failed symbols for monitoring
        if report.errors:
            for err in report.errors[:5]:  # First 5 only
                logger.warning("  Fund sync error: %s — %s", err["symbol"], err["error"])


async def _fund_sync_cron() -> None:
    """
    Background task: sync fund data from BrsApi every 15 minutes during market hours.

    Runs at market-open pace (every 15 min) while the market is open,
    and falls back to once per day (02:00 Tehran) outside market hours
    for end-of-day NAV updates.

    The sync respects BrsApi rate limits via a per-symbol delay. Execution
    is sequential because FundService/BrsApiQueryService share one
    AsyncSession (not concurrency-safe).
    """
    from services.fund_sync_service import FundSyncService, _is_market_open, _next_market_open_delay

    # The first cycle fetches 150 funds (~4 min). Running it during boot made
    # every page load compete with it; give the UI a quiet window first.
    await asyncio.sleep(120)

    while True:
        try:
            # Lazy imports to avoid circular imports at module level
            from brsapi.services.query_service import BrsApiQueryService
            from core.database import async_session_factory
            from services.fund_service import FundService

            if async_session_factory is None:
                logger.warning("Fund sync: DB not available, retrying in 60s")
                await asyncio.sleep(60)
                continue

            locker = _get_job_locker()
            if locker is None:
                await _run_fund_sync_cycle(async_session_factory, FundService, BrsApiQueryService, FundSyncService)
            else:
                # One sync per cycle across all workers: concurrent upserts of
                # the same NAV rows are not safe, and each cycle spends BrsApi
                # quota.
                async with locker.hold(
                    _FUND_SYNC_LOCK,
                    _distributed_owner("fund-sync"),
                    ttl=_FUND_SYNC_LOCK_TTL,
                ) as acquired:
                    if acquired:
                        await _run_fund_sync_cycle(
                            async_session_factory, FundService, BrsApiQueryService, FundSyncService
                        )
                    else:
                        logger.info("Fund sync already running on another worker — skipping this cycle")

        except Exception:
            logger.exception("Fund sync cron failed — retrying in 60s")
            await asyncio.sleep(60)
            continue

        # ── Next interval ──
        if _is_market_open():
            await asyncio.sleep(15 * 60)  # Every 15 min during market hours
        else:
            # Outside market hours: wait until next market open
            delay = _next_market_open_delay()
            logger.info("Market closed — next fund sync at market open (in %.0f min)", delay / 60)
            await asyncio.sleep(min(delay, 3600))  # Check at least every hour


async def _ml_model_preload() -> None:
    """Background task: warm the ModelLoader LRU cache for active symbols.

    Loads ML models for the union of the active Watchlist and Smart Screener
    symbols into the LRU cache so the first signal-generation run after
    startup doesn't pay a cold disk-load penalty. Symbols without a trained
    artifact are skipped silently by ``ModelLoader.preload()``.

    Non-blocking and defensive: a missing DB table, a failed query, or any
    other error is logged but never crashes startup. No distributed lock is
    needed — ``preload`` is read-only and idempotent (each worker warms its
    own in-memory cache).
    """
    try:
        from sqlalchemy import text

        from ml.model_loader import get_model_loader

        loader = get_model_loader()
        session_obtained = False

        async for session in get_session():
            session_obtained = True
            watchlist_symbols: list[str] = []
            screener_symbols: list[str] = []

            # 1. Active Watchlist symbols
            try:
                r = await session.execute(
                    text("SELECT symbol FROM watchlist WHERE symbol IS NOT NULL AND symbol != ''")
                )
                watchlist_symbols = [row[0] for row in r.fetchall()]
            except Exception:
                logger.debug("ML preload: watchlist query failed (table missing?)", exc_info=True)

            # 2. Active Smart Screener symbols (same universe as Screener110)
            try:
                r = await session.execute(
                    text(
                        "SELECT symbol FROM symbols "
                        "WHERE (is_active = TRUE OR is_active IS NULL) "
                        "AND symbol IS NOT NULL AND symbol != ''"
                    )
                )
                screener_symbols = [row[0] for row in r.fetchall()]
            except Exception:
                logger.debug("ML preload: screener symbols query failed", exc_info=True)

            # Union, preserving order, dedup.
            # Order matters for LRU retention: ModelLoader.preload() loads in
            # list order and keeps only the LAST ~20 models hot, so the most
            # important (watchlist) symbols must come last to stay resident.
            symbols = list(dict.fromkeys(screener_symbols + watchlist_symbols))
            if not symbols:
                logger.info("ML model preload: no active symbols found — skipping")
                break

            report = await loader.preload(symbols=symbols)
            logger.info(
                "ML model preload complete: %d loaded, %d missing (%d watchlist + %d screener symbols)",
                report.get("loaded", 0),
                len(report.get("missing", [])),
                len(watchlist_symbols),
                len(screener_symbols),
            )
            break

        if not session_obtained:
            logger.warning("ML model preload: could not obtain DB session — skipping")
    except Exception:
        logger.exception("ML model preload failed (non-fatal)")


async def _fetch_news_on_startup() -> None:
    """Background task: fetch news from RSS feeds on API startup.

    Retries up to 3 times with exponential backoff (15s, 30s, 60s) on failure.
    Guarded by a distributed lock so only one worker ingests news at boot.
    """
    if not await _with_startup_lock("news_ingest", "news-ingest"):
        return
    MAX_RETRIES = 3  # noqa: N806
    BASE_DELAY = 15  # seconds  # noqa: N806

    try:
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                from services.news_ingestion import NewsIngestionService

                logger.info("Auto-fetching news on startup (attempt %d/%d)...", attempt, MAX_RETRIES)
                session_obtained = False
                async for session in get_session():
                    session_obtained = True
                    service = NewsIngestionService(session=session)
                    stats = await service.ingest(
                        sources=None,
                        limit_per_source=30,
                        save=True,
                        verbose=False,
                        skip_sentiment=False,
                    )
                    logger.info(
                        "Startup news fetch complete: fetched=%d saved=%d",
                        stats.get("fetched", 0),
                        stats.get("saved", 0),
                    )
                if not session_obtained:
                    raise RuntimeError("Could not obtain DB session for startup news fetch")

                return  # Success — exit retry loop

            except Exception:
                if attempt < MAX_RETRIES:
                    delay = BASE_DELAY * (2 ** (attempt - 1))  # 15s, 30s, 60s
                    logger.warning(
                        "Startup news fetch failed (attempt %d/%d) — retrying in %ds",
                        attempt,
                        MAX_RETRIES,
                        delay,
                    )
                    await asyncio.sleep(delay)
                else:
                    logger.exception("Startup news fetch failed after %d attempts — giving up", MAX_RETRIES)
    finally:
        await _release_startup_lock("news_ingest")


async def _brsapi_startup_sync() -> None:
    """
    Startup sync: fetch ALL BrsApi endpoints in order.
    Respects rate limits automatically (the rate limiter enforces 10K/day, 500/5min).

    Retries up to 3 times with exponential backoff (30s, 60s, 120s) on failure.
    Guarded by a distributed lock (``startup:brsapi_sync``) so concurrent
    workers — or the API alongside the SchedulerApp — never run the full
    sync at the same time and race on the same tables.
    """
    if not await _with_startup_lock("brsapi_sync", "brsapi-sync"):
        return
    # Give the first page loads a quiet window: the full sync hammers the DB and
    # the BrsApi rate limiter, which made the dashboard/data pages crawl for the
    # first minutes after every restart.
    await asyncio.sleep(60)
    MAX_RETRIES = 3  # noqa: N806
    BASE_DELAY = 30  # seconds  # noqa: N806

    try:
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                from brsapi.client import get_client
                from brsapi.services.sync_service import BrsApiSyncService

                logger.info("=" * 60)
                logger.info(
                    "BrsApi STARTUP SYNC — attempt %d/%d — fetching ALL endpoints in order", attempt, MAX_RETRIES
                )
                logger.info("=" * 60)

                client = await get_client()
                session_obtained = False

                async for session in get_session():
                    session_obtained = True
                    service = BrsApiSyncService(client=client, session=session)

                    # sync_all runs every endpoint in sequence, respecting rate limits
                    reports = await service.sync_all(session)

                    # Log summary
                    ok = sum(1 for r in reports if r.success)
                    fail = sum(1 for r in reports if not r.success)
                    skipped = sum(1 for r in reports if r.skipped)
                    total_items = sum(r.items_count for r in reports)
                    total_ms = sum(r.duration_ms for r in reports)

                    logger.info("=" * 60)
                    logger.info("STARTUP SYNC COMPLETE: %d ok, %d failed, %d skipped", ok, fail, skipped)
                    logger.info("Total items synced: %d | Total time: %.1fs", total_items, total_ms / 1000)
                    logger.info("=" * 60)

                    for r in reports:
                        status = "OK" if r.success else ("SKIP" if r.skipped else "FAIL")
                        logger.info(
                            "  [%s] %s — %d items, %.0fms%s",
                            status,
                            r.endpoint,
                            r.items_count,
                            r.duration_ms,
                            f" — {r.error}" if r.error else "",
                        )

                    # Log rate limiter status
                    from brsapi.rate_limiter import get_rate_limiter

                    rl_status = get_rate_limiter().status()
                    g = rl_status["global"]
                    logger.info(
                        "Rate limits: daily %d/%d (%.0f%%) | 5min %d/%d (%.0f%%)",
                        g["daily_count"],
                        g["daily_limit"],
                        g["daily_used_pct"],
                        g["5min_count"],
                        g["5min_limit"],
                        g["5min_used_pct"],
                    )

                    break

                if not session_obtained:
                    raise RuntimeError("Could not obtain DB session for BrsApi startup sync")

                return  # Success — exit retry loop

            except Exception:
                if attempt < MAX_RETRIES:
                    delay = BASE_DELAY * (2 ** (attempt - 1))  # 30s, 60s, 120s
                    logger.warning(
                        "BrsApi startup sync failed (attempt %d/%d) — retrying in %ds",
                        attempt,
                        MAX_RETRIES,
                        delay,
                    )
                    await asyncio.sleep(delay)
                else:
                    logger.exception("BrsApi startup sync failed after %d attempts — giving up", MAX_RETRIES)
    finally:
        await _release_startup_lock("brsapi_sync")


# ── Lifespan ──


async def _startup_maintenance() -> None:
    """Give foreground requests the pool first, then run one-off work in sequence."""
    await asyncio.sleep(30)
    for job in (_decision_engine_startup_seed, _fetch_news_on_startup, _brsapi_startup_sync):
        try:
            await job()
        except Exception:
            logger.exception("Startup maintenance failed: %s", job.__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    scheduler_app = None
    embedded_scheduler_enabled = _should_start_embedded_scheduler()
    setup_logging()

    # Sentry first (optional, env-guarded) so startup failures are captured too.
    try:
        from core.observability_sentry import init_sentry

        init_sentry(settings)
    except Exception:
        logger.warning("Sentry init failed (optional)", exc_info=True)

    try:
        settings.validate_production()
    except Exception:
        # Never boot a production process with an invalid security
        # configuration. Development keeps the historical warning-only
        # behavior, but production must fail closed so a bad SECRET_KEY,
        # CORS policy, or insecure cookie cannot reach live traffic.
        if settings.is_production:
            logger.critical("Production configuration validation failed", exc_info=True)
            raise
        logger.warning("Production validation skipped (development mode)", exc_info=True)

    # Database: fail fast in production; resilient in dev
    # EX-12: track success so DB-dependent startup tasks can be skipped when
    # the engine is unavailable — prevents cascading failures at every task.
    _db_ready = False
    try:
        await init_database()
        _db_ready = True
    except Exception:
        logger.exception("Database init failed")
        if settings.is_production:
            raise  # DB unavailable is not recoverable in production
        logger.warning("Continuing without DB (development mode only); DB-dependent startup tasks will be skipped")

    # ML models: optional
    try:
        register_all_models()
    except Exception:
        logger.warning("ML model registration failed (optional)")

    # Cache: resilient init
    cache = get_cache()
    try:
        await cache.initialize()
    except Exception:
        logger.warning("Cache init failed, using null cache")

    # Hydrate orchestrator cron/alert state from Redis (multi-worker sync)
    await _load_cron_state_from_store()

    # ── Start BrsApi usage recorder (daily usage report for admin) ──
    try:
        from brsapi.usage_recorder import get_usage_recorder

        get_usage_recorder().start()
        logger.info("BrsApi usage recorder started — flushing daily usage every 60s")
    except Exception:
        logger.warning("BrsApi usage recorder failed to start")

    # ── Start accuracy outcome flusher (audit S2: no silent outcome loss) ──
    try:
        from services.accuracy_outcome_queue import get_accuracy_outcome_queue

        get_accuracy_outcome_queue().start()
        logger.info("Accuracy outcome queue flusher started — flushing every 30s")
    except Exception:
        logger.warning("Accuracy outcome flusher failed to start")

    # ── Register rate limit notification callback ──
    try:
        from brsapi.rate_limiter import get_rate_limiter

        rl = get_rate_limiter()
        rl.on_threshold(_rate_limit_notify)
        logger.info(
            "Rate limiter initialized: daily=%d, 5min=%d",
            rl._daily_limit,
            rl._five_min_limit,
        )
    except Exception:
        logger.warning("Rate limiter notification setup failed")

    # ── Start BrsApi scheduler (periodic sync jobs) ──
    # Skip when DISABLE_SCHEDULER_IN_API=1 so the dedicated scheduler container
    # (Dockerfile.scheduler) is the sole owner of the job triggers. Without this
    # guard all API replicas AND the scheduler each start the same 29+ APScheduler
    # jobs, causing every trigger to fire N+1 times per interval (EX-13).
    # Development/test defaults keep heavy jobs out of the API event loop;
    # set ENABLE_SCHEDULER_IN_API=1 only when this process is the job owner.
    scheduler_schema_ready = True
    if embedded_scheduler_enabled:
        try:
            from apps.scheduler.app import SchedulerApp

            scheduler_app = SchedulerApp()
            scheduler_schema_ready = await scheduler_app._schema_is_current()
            if not scheduler_schema_ready:
                scheduler_app = None
                logger.critical(
                    "Embedded scheduler startup blocked: database schema migration mismatch"
                )
            else:
                scheduler_app.start()
                job_count = len(scheduler_app.scheduler.get_jobs())
                logger.info("BrsApi scheduler started with %d periodic jobs", job_count)
        except Exception:
            scheduler_schema_ready = False
            scheduler_app = None
            logger.exception("BrsApi scheduler startup failed — periodic syncs disabled")

    api_background_jobs_enabled = _should_start_api_background_jobs(
        db_ready=_db_ready,
        scheduler_enabled=embedded_scheduler_enabled,
        schema_ready=scheduler_schema_ready,
    )
    if api_background_jobs_enabled:
        _track_background_task(_startup_maintenance(), "startup-maintenance")
    else:
        logger.info(
            "API does not own scheduled jobs — skipping startup maintenance and provider sync"
        )

    # ── Start RealtimeService (WebSocket broadcasting) ──
    try:
        from services.realtime_service import get_realtime_service

        rt_service = get_realtime_service()
        await rt_service.start()
    except Exception:
        logger.exception("RealtimeService startup failed — WebSocket broadcasting disabled")

    # ── Start the Armor precompute event subscriber ──
    # Cross-process Celery workers publish contract events to Redis
    # (armor:events); without this hook they would only be consumed once the
    # first dashboard WebSocket client connects.
    try:
        from api.ws_manager import get_armor_ws_manager

        await get_armor_ws_manager().start_subscriber()
        logger.info("Armor precompute event subscriber started (channel: armor:events)")
    except Exception:
        logger.warning("Armor precompute event subscriber failed to start", exc_info=True)

    if api_background_jobs_enabled:
        # ── Hourly orchestrator cron (signal generation + outcome tracking + auto-retrain) ──
        _track_background_task(_orchestrator_hourly_cron(), "orchestrator-hourly-cron")
        logger.info("Orchestrator hourly cron started — generating signals every 3600s")

        _track_background_task(_fund_sync_cron(), "fund-sync-cron")
        logger.info("Fund sync cron started — updating fund data every 15 min")

        # Signals and models load on demand. Eager rebuilding the full market
        # in every API process competes with the first dashboard requests.
        if settings.api_eager_warmup:
            from apps.api.endpoints.multi_market_signals import warm_signal_cache

            _track_background_task(warm_signal_cache(), "signal-cache-warmup")
            _track_background_task(_ml_model_preload(), "ml-model-preload")
    else:
        logger.info(
            "API does not own scheduled jobs — skipping orchestrator-cron, "
            "signal-cache-warmup, fund-sync-cron, ml-model-preload"
        )

    logger.info("Starting %s", settings.app_name)
    yield

    # Stop producers before closing their DB/Redis dependencies. This also
    # handles CancelledError explicitly through gather(return_exceptions=True).
    await _stop_background_tasks()

    # Audit I2: shutdown must never abort on the first failure, but a blanket
    # ``suppress(Exception)`` also hid real close errors (leaked pools, sockets).
    # Each step logs its own failure and shutdown continues.
    async def _shutdown_step(name: str, close: Any) -> None:
        try:
            await close()
        except Exception:
            logger.exception("Shutdown step failed: %s", name)

    async def _close_armor_ws() -> None:
        from api.ws_manager import get_armor_ws_manager

        await get_armor_ws_manager().shutdown()

    async def _close_scheduler() -> None:
        if scheduler_app is not None:
            # EX-15: APScheduler.shutdown() is synchronous; wait=False lets the
            # event loop continue closing its remaining async resources instead
            # of blocking here. Running jobs may not complete cleanly — the
            # dedicated 'scheduler' service (Dockerfile.scheduler) owns job
            # triggers in production, so the API replica carries no long-running
            # jobs that need a graceful drain.
            scheduler_app.scheduler.shutdown(wait=False)

    async def _close_realtime() -> None:
        from services.realtime_service import get_realtime_service

        rt_service = get_realtime_service()
        await rt_service.stop()

    async def _close_brsapi_client() -> None:
        from brsapi.client import close_client

        await close_client()

    async def _close_usage_recorder() -> None:
        from brsapi.usage_recorder import get_usage_recorder

        await get_usage_recorder().stop()

    async def _close_outcome_queue() -> None:
        from services.accuracy_outcome_queue import get_accuracy_outcome_queue

        await get_accuracy_outcome_queue().stop()

    await _shutdown_step("armor-ws-manager", _close_armor_ws)
    await _shutdown_step("scheduler", _close_scheduler)
    await _shutdown_step("realtime-service", _close_realtime)
    await _shutdown_step("cache", cache.close)
    await _shutdown_step("brsapi-client", _close_brsapi_client)
    await _shutdown_step("usage-recorder", _close_usage_recorder)
    await _shutdown_step("accuracy-outcome-queue", _close_outcome_queue)
    await _shutdown_step("database", close_database)
    logger.info("Shutting down %s", settings.app_name)


def create_app() -> FastAPI:
    app = FastAPI(
        title=settings.api_title,
        version=settings.api_version,
        docs_url=None if settings.is_production else "/docs",
        openapi_url=None if settings.is_production else "/openapi.json",
        lifespan=lifespan,
    )

    app.add_middleware(SecurityMiddleware)
    app.add_middleware(CSRFMiddleware)
    app.add_middleware(InputSanitizationMiddleware)
    app.add_middleware(TimingMiddleware)
    app.add_middleware(MetricsMiddleware)
    app.add_middleware(LoggingMiddleware)
    app.add_middleware(RateLimitMiddleware)
    # CORSMiddleware second-to-outermost so error responses (429/403/401) always
    # carry CORS headers, letting the browser read the error body cross-origin.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    # RequestContextMiddleware LAST → OUTERMOST layer so every downstream
    # middleware/handler can read request.state.trace_id.
    app.add_middleware(RequestContextMiddleware)

    register_error_handlers(app)

    @app.get("/")
    async def root():
        # /docs is disabled in production (docs_url=None); return a minimal
        # landing payload instead of redirecting to a non-existent URL.
        if settings.is_production:
            from fastapi.responses import JSONResponse as _JSONResponse

            return _JSONResponse({"status": "ok", "version": settings.api_version})
        return RedirectResponse(url="/docs")

    # ── Prometheus metrics ──
    @app.get(settings.metrics_path, include_in_schema=False)
    async def metrics(_user: dict = Depends(require_roles("admin"))):
        """Prometheus text exposition of in-process metrics."""
        return PlainTextResponse(
            get_prometheus_exporter().export_prometheus(),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    # ── Orchestrator cron status endpoint ──
    @app.get(f"{settings.api_prefix}/orchestrator-cron-status")
    async def orchestrator_cron_status(_user: dict = Depends(require_roles("admin"))):
        """Get the status of the hourly orchestrator cron."""
        from schemas.common.responses import ApiResponse

        await _load_cron_state_from_store()
        data = dict(_cron_state)
        data["history"] = list(data["history"])
        data["alerts"] = dict(_alert_state)
        # Derived health status for frontend display
        in_crisis = _alert_state["was_in_failure_streak"] > 0.0 or _alert_state["was_accuracy_below_50"] > 0.0
        data["health"] = {
            "status": "in_crisis" if in_crisis else "healthy",
            "failure_streak_active": _alert_state["was_in_failure_streak"] > 0.0,
            "accuracy_below_50_active": _alert_state["was_accuracy_below_50"] > 0.0,
            "last_critical_alert_sent": max(_alert_state["consecutive_failures"], _alert_state["accuracy_drop"]),
        }
        return ApiResponse(success=True, data=data)

    @app.get(f"{settings.api_prefix}/orchestrator-cron-history")
    async def orchestrator_cron_history(_user: dict = Depends(require_roles("admin"))):
        """Get the rotating history of the last 100 cron runs.

        Each entry: {run, timestamp, signals, accuracy, retrain_count, success, error?, source?}
        Useful for frontend timeline charts showing signal counts and accuracy trends.
        """
        from schemas.common.responses import ApiResponse

        await _load_cron_state_from_store()
        return ApiResponse(success=True, data=list(_cron_state["history"]))

    @app.post(f"{settings.api_prefix}/orchestrator-cron/toggle")
    async def orchestrator_cron_toggle(
        _user: dict = Depends(require_roles("admin")),
    ):
        """Enable or disable the hourly orchestrator cron."""
        # The transaction reloads under a distributed lock, so two admins
        # toggling on different workers can never lose an update.
        async with _cron_state_transaction():
            _cron_state["enabled"] = not _cron_state["enabled"]
            enabled = _cron_state["enabled"]

        from schemas.common.responses import ApiResponse

        return ApiResponse(success=True, data={"enabled": enabled})

    @app.post(f"{settings.api_prefix}/orchestrator-cron/run-now")
    async def orchestrator_cron_run_now(
        _user: dict = Depends(require_roles("admin")),
    ):
        """Trigger an immediate orchestrator run (does not wait for the hourly tick).

        Returns the full orchestrator report including signals, accuracy, and retrain status.
        """
        # Acquire the same distributed lock the hourly tick uses so a manual
        # run cannot overlap an in-progress cron tick on any worker.
        from fastapi import HTTPException as _HTTPException

        from schemas.common.responses import ApiResponse
        from services.quant_signal_orchestrator import QuantSignalOrchestrator

        locker = _get_job_locker()
        if locker is not None:
            async with locker.hold(
                _HOURLY_CRON_LOCK,
                _distributed_owner("run-now"),
                ttl=_HOURLY_CRON_LOCK_TTL,
            ) as acquired:
                if not acquired:
                    raise _HTTPException(
                        status_code=409,
                        detail="Orchestrator is already running — wait for the current tick to finish",
                    )
                orchestrator = QuantSignalOrchestrator()
                report = await orchestrator.generate(
                    market_filter="all",
                    timeframe_filter="all",
                    min_confidence=0.35,
                    limit=100,
                    use_ml=True,
                    use_voting=True,
                    use_confidence_calibration=True,
                )
        else:
            orchestrator = QuantSignalOrchestrator()
            report = await orchestrator.generate(
                market_filter="all",
                timeframe_filter="all",
                min_confidence=0.35,
                limit=100,
                use_ml=True,
                use_voting=True,
                use_confidence_calibration=True,
            )
        d = report.to_dict()

        # Record the manual run in shared state (same critical section the
        # hourly tick uses, so run numbering stays consistent across workers).
        await _commit_cron_run(
            success=True,
            signals=len(d.get("signals", [])),
            accuracy=d.get("accuracy", {}),
            retrain_count=len(d.get("retrain", [])),
            source="manual",
        )

        return ApiResponse(success=True, data=d)

    # ── Rate limit status endpoint ──
    @app.get(f"{settings.api_prefix}/rate-limits")
    async def rate_limit_status(_user: dict = Depends(require_roles("admin"))):
        """Check BrsApi rate limit status (daily, 5min, per-endpoint)."""
        from brsapi.rate_limiter import get_rate_limiter
        from schemas.common.responses import ApiResponse

        return ApiResponse(success=True, data=get_rate_limiter().status())

    # ── Cache health / stats endpoint ──
    @app.get(f"{settings.api_prefix}/cache-stats")
    async def cache_stats(_user: dict = Depends(require_roles("admin"))):
        """Expose screener cache health metrics for the admin dashboard.

        Returns hit rate, eviction count, size, and TTL for both caches:
          - score_cache: ScoringEngine results cache (ScreenerPipeline)
          - prebuilt_cache: quote+history prebuilt data cache (ScreenerService)
        """
        import time as _time

        from apps.api.endpoints.market import _AGG_CACHE, _AGG_TTL
        from schemas.common.responses import ApiResponse
        from services.screener_service import ScreenerPipeline, ScreenerService

        now = _time.monotonic()
        agg_entries = [
            {
                "key": key,
                "age_s": round(now - hit[0], 1),
                "ttl_s": _AGG_TTL,
                "data_as_of": hit[2],
            }
            for key, hit in _AGG_CACHE.items()
        ]
        return ApiResponse(
            success=True,
            data={
                "score_cache": ScreenerPipeline._score_cache.stats,
                "prebuilt_cache": ScreenerService._prebuilt_cache.stats,
                "agg_cache": {"ttl_s": _AGG_TTL, "entries": agg_entries},
            },
        )

    router = Router()
    app.include_router(router.setup(), prefix=settings.api_prefix)
    install_openapi_security(app)

    return app


app = create_app()
