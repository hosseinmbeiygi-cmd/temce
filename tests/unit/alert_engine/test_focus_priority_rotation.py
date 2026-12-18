"""Exercise the actual priority cycle with fake sessions and no provider."""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.alert_engine import focus_refresh as refresh
from services.alert_engine.focus import FocusSymbol

START = datetime.fromtimestamp(120 * 120, tz=UTC)


@pytest.fixture
def cycle(monkeypatch):
    ids = [str(i) for i in range(10, 22)]
    universe = [
        FocusSymbol(f"symbol-{code}", code, code, "stock") for code in ids
    ]
    session = AsyncMock()
    session.__aenter__.return_value = session
    monkeypatch.setattr(refresh, "_last_priority_attempt", None, raising=False)
    monkeypatch.setattr(refresh, "focus_universe", AsyncMock(return_value=universe))
    lock = AsyncMock(return_value=True)
    attempt = AsyncMock(return_value={"history": {"ok": True}})
    monkeypatch.setattr(refresh, "_lock", lock)
    monkeypatch.setattr(refresh, "refresh_focus_symbol", attempt)
    monkeypatch.setattr("jobs.market_hours.tehran_market_open_for_decision", lambda _: False)

    async def run(tick):
        return await refresh.refresh_priority_cycle(
            lambda: session, now=START + timedelta(minutes=2 * tick)
        )

    def codes():
        return [call.args[1].ins_code for call in attempt.await_args_list]

    return ids, universe, attempt, lock, run, codes


@pytest.mark.asyncio
async def test_full_batches_continue_without_repeating_earlier_ids(cycle):
    ids, _, _, _, run, codes = cycle
    assert (await run(0))["symbols"] == 5
    assert (await run(1))["symbols"] == 5
    assert (await run(2))["symbols"] == 5
    assert codes() == ids + ids[:3]


@pytest.mark.asyncio
async def test_time_budget_cutoff_does_not_skip_unattempted_ids(cycle, monkeypatch):
    ids, _, attempt, _, run, codes = cycle
    clock = [0.0]
    monkeypatch.setattr(refresh, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    async def slow_first_two(*args, **kwargs):
        clock[0] += refresh.RUN_SECONDS / 2
        return {}

    attempt.side_effect = slow_first_two
    assert (await run(0))["symbols"] == 2
    attempt.side_effect = None
    await run(1)
    assert codes() == ids[:7]


@pytest.mark.asyncio
async def test_timed_out_attempt_advances_but_global_lock_denial_does_not(cycle):
    ids, _, attempt, lock, run, codes = cycle
    await run(0)
    lock.return_value = False
    assert (await run(1))["locked"] is True
    lock.return_value = True
    attempt.side_effect = TimeoutError
    assert (await run(2))["symbols"] == 0
    attempt.side_effect = None
    await run(3)
    assert codes() == ids[:11]


@pytest.mark.asyncio
async def test_removed_cursor_resumes_at_next_larger_existing_id(cycle):
    ids, universe, _, _, run, codes = cycle
    await run(0)
    universe.pop(4)
    await run(1)
    assert codes() == ids[:10]
