"""Offline structural invariants for the BrsApi job registry.

These do not touch the network or the DB. They pin the properties that make
the scheduler safe and quota-aware, so a future edit that drops a
``market_hours_only`` flag, breaks a crontab, collides two job names or two
APScheduler ids fails loudly here instead of quietly burning the free BrsApi
daily quota or silently not firing a job.
"""

from __future__ import annotations

import datetime as dt

import pytest
import pytz
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from brsapi.jobs.registry import get_brsapi_job_registry

# Jobs whose intent is "only poll while the Tehran market is open" â€” the free
# BrsApi tier's daily quota is reserved for these.
_REALTIME_MARKET_JOBS = (
    "brsapi_all_symbols",
    "brsapi_index",
    "brsapi_index_farabours",
    "brsapi_index_selected",
    "brsapi_options",
    "brsapi_ime_futures",
    "brsapi_ime_options",
    "brsapi_ime_certificates",
    "brsapi_ime_funds",
)


def test_job_names_are_unique() -> None:
    registry = get_brsapi_job_registry()
    names = [job.name for job in registry.all]
    assert len(names) == len(set(names)), f"duplicate job names: {names}"
    assert all(name for name in names), "a job has an empty name"


def test_every_cron_is_valid_crontab_or_positive_interval() -> None:
    import pytz

    registry = get_brsapi_job_registry()
    tz = pytz.timezone("Asia/Tehran")
    for job in registry.all:
        if isinstance(job.cron, int):
            assert job.cron > 0, f"{job.name}: interval seconds must be positive"
        elif isinstance(job.cron, str):
            # Raises ValueError on a malformed expression.
            CronTrigger.from_crontab(job.cron, timezone=tz)
        else:
            pytest.fail(f"{job.name}: cron must be an int interval or crontab string")


def test_realtime_market_jobs_are_market_hours_gated() -> None:
    registry = get_brsapi_job_registry()
    for name in _REALTIME_MARKET_JOBS:
        job = registry.get(name)
        assert job is not None, f"{name} is not registered"
        assert job.market_hours_only, f"{name} lost its market-hours gate"


def test_all_three_index_feeds_run_every_minute_with_the_correct_type() -> None:
    registry = get_brsapi_job_registry()
    expected = {
        "brsapi_index": "1",
        "brsapi_index_farabours": "2",
        "brsapi_index_selected": "3",
    }
    for name, index_type in expected.items():
        job = registry.get(name)
        assert job is not None
        assert job.cron == 60
        assert job.params == {"type": index_type}


def test_all_symbols_feed_runs_every_minute_for_all_five_market_groups() -> None:
    job = get_brsapi_job_registry().get("brsapi_all_symbols")
    assert job is not None
    assert job.cron == "*/1 8-12 * * *"
    assert job.market_hours_only is True


def test_all_symbols_feed_starts_at_pre_open_tehran() -> None:
    trigger = CronTrigger.from_crontab(
        get_brsapi_job_registry().get("brsapi_all_symbols").cron,
        timezone=pytz.timezone("Asia/Tehran"),
    )
    before_pre_open = pytz.timezone("Asia/Tehran").localize(dt.datetime(2026, 12, 6, 8, 44))
    next_fire = trigger.get_next_fire_time(None, before_pre_open)

    assert next_fire is not None
    # Cron wakes on every minute in the 08:00 hour; the market-hours gate,
    # not cron, rejects 08:44 and admits the first actual fetch at 08:45.
    assert (next_fire.hour, next_fire.minute) == (8, 44)


def test_unimplemented_placeholder_job_is_not_scheduled() -> None:
    """A no-op job must be disabled, not scheduled.

    ``gold_daily_history`` is an explicit placeholder (it only logs and
    returns). A function job that returns normally is reported as
    ``success=True`` by ``_run_direct_job``, so scheduling it produced a green
    nightly job that wrote nothing — a false-green ops signal. It must stay
    registered and callable but not enabled by default.
    """
    from brsapi.jobs.gold_desk_jobs import GOLD_DESK_JOBS

    by_name = {job.name: job for job in GOLD_DESK_JOBS}
    placeholder = by_name["gold_daily_history"]
    assert placeholder.enabled is False, (
        "gold_daily_history is a no-op placeholder; scheduling it reports a "
        "false success every night"
    )


def test_codal_job_uses_wider_office_hours_window() -> None:
    job = get_brsapi_job_registry().get("brsapi_codal")
    assert job is not None
    # Announcements are published after the session, so Codal follows the
    # wider 08:00-18:00 window rather than the trading session.
    assert job.market_hours_only is True
    assert job.codal_window is True


def test_codal_free_tier_schedule_stays_within_twenty_daily_requests() -> None:
    job = get_brsapi_job_registry().get("brsapi_codal")
    assert job is not None
    # 08:00–18:00 at one request/hour is below the documented free daily cap.
    assert job.cron == 3600


def test_apscheduler_registration_succeeds_with_unique_ids() -> None:
    """Every enabled job registers once, with a distinct APScheduler id."""
    scheduler = AsyncIOScheduler(timezone="Asia/Tehran")
    registry = get_brsapi_job_registry()

    registry.register_with_apscheduler(scheduler)

    ids = [job.id for job in scheduler.get_jobs()]
    assert len(ids) == len(registry.enabled)
    assert len(ids) == len(set(ids)), "APScheduler id collision"
    # Registration does not start the scheduler; nothing should be pending.
    assert scheduler.running is False
