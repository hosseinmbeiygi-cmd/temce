"""Unit tests for apps.scheduler.app — SchedulerApp class.

Tests APScheduler integration, job registration, and lifecycle.
"""

from __future__ import annotations

import contextlib
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# ── Fixtures ─────────────────────────────────────────────────


@pytest.fixture
def scheduler_app():
    """Create a SchedulerApp instance with a mocked APScheduler."""
    from apps.scheduler.app import SchedulerApp

    app = SchedulerApp()
    # Replace the real APScheduler with a mock so tests don't start threads
    app.scheduler = MagicMock()
    return app


# ── Initialization ──────────────────────────────────────────


def test_init_creates_scheduler():
    """Verify SchedulerApp creates an AsyncIOScheduler on init."""
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    from apps.scheduler.app import SchedulerApp

    app = SchedulerApp()
    assert isinstance(app.scheduler, AsyncIOScheduler)
    if app.scheduler.running:
        app.scheduler.shutdown(wait=False)


def test_scheduler_entrypoint_configures_safe_logging_before_startup():
    """The scheduler must not use structlog's raw cp1252 console fallback."""
    import inspect

    from apps.scheduler import __main__ as scheduler_main

    source = inspect.getsource(scheduler_main)
    assert "from core.logging import get_logger, setup_logging" in source
    assert "setup_logging()" in source


# ── add_job ─────────────────────────────────────────────────


def test_add_job_calls_scheduler_add_job(scheduler_app):
    """add_job should delegate to APScheduler's add_job."""
    scheduler_app.add_job("sync_quotes", trigger="interval", minutes=5)
    scheduler_app.scheduler.add_job.assert_called_once()
    # The first arg is the wrapper function, second is the trigger type
    call_args = scheduler_app.scheduler.add_job.call_args
    assert call_args[0][1] == "interval"  # trigger
    assert "minutes" in call_args[1]
    assert call_args[1]["minutes"] == 5


def test_add_job_default_trigger_is_interval(scheduler_app):
    """Default trigger should be 'interval'."""
    scheduler_app.add_job("test_job")
    call_args = scheduler_app.scheduler.add_job.call_args
    assert call_args[0][1] == "interval"


# ── start ────────────────────────────────────────────────────


def test_start_adds_default_jobs(scheduler_app):
    """start() should register legacy jobs (SyncInstrumentsJob, SyncQuotesJob, SyncCodalJob, NewsIngestionJob) + BrsApi registry jobs."""
    scheduler_app.start()
    # APScheduler.start() must be called
    scheduler_app.scheduler.start.assert_called_once()
    # 4 legacy jobs + BrsApi registry jobs = at least 4
    assert scheduler_app.scheduler.add_job.call_count >= 4


def test_start_does_not_add_legacy_sync_instruments_fetch(scheduler_app):
    scheduler_app.start()
    calls = scheduler_app.scheduler.add_job.call_args_list
    assert not any(call[1].get("id") == "SyncInstrumentsJob" for call in calls)


def test_start_does_not_add_legacy_sync_quotes_fetch(scheduler_app):
    scheduler_app.start()
    assert not any(
        call[1].get("id") == "SyncQuotesJob"
        for call in scheduler_app.scheduler.add_job.call_args_list
    )


def test_start_does_not_schedule_legacy_duplicate_brsapi_fetches(scheduler_app):
    """The canonical BrsApi registry must be the sole live fetch scheduler.

    ``SyncInstrumentsJob`` and ``SyncQuotesJob`` used to fetch the same
    AllSymbols/type-1 and Index/type-1 payloads again.  The snapshot-to-quotes
    bridge remains scheduled; only the duplicate provider calls are removed.
    """
    scheduler_app.start()
    ids = {call[1].get("id") for call in scheduler_app.scheduler.add_job.call_args_list}

    assert "SyncInstrumentsJob" not in ids
    assert "SyncQuotesJob" not in ids
    assert "SyncSnapshotsToQuotesJob" in ids


def test_start_applies_interval_overrides_to_nav_and_alert_jobs(scheduler_app, monkeypatch):
    """The configurable BrsApi cadence also covers scheduler-owned data jobs."""
    import brsapi.jobs.registry as registry_module

    monkeypatch.setattr(
        registry_module.brsapi_settings,
        "job_intervals",
        '{"SyncNavAllJob": 60, "SyncNavAlertedFundsJob": 3600, "SyncAlertedSymbolsJob": 86400}',
    )

    scheduler_app.start()
    calls = {
        call[1].get("id"): call
        for call in scheduler_app.scheduler.add_job.call_args_list
        if call[1].get("id")
    }

    assert calls["SyncNavAllJob"][0][1] == "interval"
    assert calls["SyncNavAllJob"][1]["seconds"] == 60
    assert calls["SyncNavAlertedFundsJob"][1]["seconds"] == 3600
    assert calls["SyncAlertedSymbolsJob"][1]["seconds"] == 86400


def test_start_adds_sync_codal(scheduler_app):
    scheduler_app.start()
    calls = scheduler_app.scheduler.add_job.call_args_list
    codal_call = None
    for call in calls:
        kwargs = call[1]
        # Codal publishes throughout the day; the v2 page is 20 rows, so the
        # incremental poll runs every 30 minutes.
        if "minutes" in kwargs and kwargs.get("minutes") == 30:
            codal_call = call
            break
    assert codal_call is not None, "sync_codal job not found with minutes=30"


def test_start_adds_sync_news(scheduler_app):
    scheduler_app.start()
    calls = scheduler_app.scheduler.add_job.call_args_list
    news_call = None
    for call in calls:
        kwargs = call[1]
        if "minutes" in kwargs and kwargs.get("minutes") == 10:
            news_call = call
            break
    assert news_call is not None, "sync_news job not found with minutes=10"


def test_start_schedules_live_signal_generation_every_two_minutes(scheduler_app):
    import inspect

    scheduler_app.start()
    calls = scheduler_app.scheduler.add_job.call_args_list
    source = inspect.getsource(type(scheduler_app).start)
    assert '"SignalGenerationJob"' in source
    signal_calls = [
        call
        for call in calls
        if call[1].get("minutes") == 2
        and call[1].get("coalesce") is True
        and call[1].get("replace_existing") is True
    ]
    assert signal_calls, "live signal-generation job not scheduled"



def test_start_adds_opt_in_post_market_backup(scheduler_app):
    scheduler_app.start()
    calls = scheduler_app.scheduler.add_job.call_args_list
    backup_call = next(
        (
            call
            for call in calls
            if call[1].get("hour") == 15
            and call[1].get("minute") == 30
            and call[1].get("replace_existing") is True
        ),
        None,
    )
    assert backup_call is not None, "opt-in post-market backup job not found"


# ── run_forever ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_run_forever_fails_closed_when_schema_is_not_current():
    """The dedicated scheduler must not run jobs against a stale schema."""
    from apps.scheduler.app import SchedulerApp

    app = SchedulerApp()
    app.scheduler = MagicMock()

    with patch.object(app, "_schema_is_current", new=AsyncMock(return_value=False)), pytest.raises(
        RuntimeError, match="schema migration mismatch"
    ):
        await app.run_forever()

    app.scheduler.start.assert_not_called()


@pytest.mark.asyncio
async def test_run_forever_calls_start():
    """Verify run_forever calls start() then sleeps."""
    from apps.scheduler.app import SchedulerApp

    app = SchedulerApp()
    app.scheduler = MagicMock()

    # Mock asyncio.sleep to raise CancelledError on first call so the loop exits
    import asyncio

    async def run_until_start():
        task = asyncio.create_task(app.run_forever())
        # Give the event loop a chance to execute the task
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    with patch.object(app, "_schema_is_current", new=AsyncMock(return_value=True)):
        await run_until_start()

    # start() should have been called
    app.scheduler.start.assert_called_once()


# ── Job Wrapper ─────────────────────────────────────────────


def test_add_job_wrapper_calls_dispatcher(scheduler_app):
    """The wrapper function inside add_job should call job_dispatcher.dispatch."""
    from jobs.job_dispatcher import job_dispatcher

    # Actually grab the wrapper via the mock call
    scheduler_app.add_job("sync_test", trigger="interval", seconds=1)
    call_args = scheduler_app.scheduler.add_job.call_args
    wrapper_fn = call_args[0][0]

    # Call the wrapper and verify it dispatches
    with patch.object(job_dispatcher, "dispatch", new_callable=AsyncMock) as mock_dispatch:
        import asyncio

        asyncio.run(wrapper_fn())
        mock_dispatch.assert_awaited_once_with("sync_test")


@pytest.mark.asyncio
async def test_signal_generation_does_not_fallback_when_queue_publish_fails(scheduler_app):
    """A Redis queue outage must not run signal generation in every replica."""
    scheduler_app._queue_enabled = True
    scheduler_app._publisher = MagicMock()
    scheduler_app._publisher.publish = AsyncMock(return_value=None)

    with patch("apps.scheduler.app.job_dispatcher.dispatch", new_callable=AsyncMock) as dispatch:
        await scheduler_app._execute("SignalGenerationJob")

    dispatch.assert_not_awaited()
    scheduler_app._publisher.publish.assert_awaited_once_with("SignalGenerationJob")
