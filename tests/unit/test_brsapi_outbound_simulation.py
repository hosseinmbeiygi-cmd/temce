"""Simulation tests for the outbound BrsApi rate limiter.

Verifies the program-wide 5,000/day hard ceiling, any smaller configured
daily limit, and the 5-minute pacing. All tests run without network.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from brsapi.rate_limiter import RateLimiter

# ── helpers ───────────────────────────────────────────────────────


def _stub_sleep(*_args, **_kwargs) -> None:  # noqa: ANN001 — patch target
    """Replace ``asyncio.sleep`` so the limiter never actually blocks."""
    return None


@pytest.fixture(autouse=True)
def _no_sleep():
    """Patch asyncio.sleep everywhere the limiter awaits it."""
    with patch("asyncio.sleep", _stub_sleep):
        yield


async def _drain(
    limiter: RateLimiter,
    n: int,
    key: str = "tsetmc",
    *,
    category_cap: int | None = None,
) -> list[Exception | None]:
    """Issue ``n`` acquire() calls; return the per-call exception (None on success).

    ``category_cap`` widens the per-category token-bucket so the GLOBAL
    limits are the only thing being tested (default bucket is 30 tokens
    with no refill, which would trip the test before the global caps do).
    """
    if category_cap is not None:
        limiter.configure(key, category_cap)
    results: list[Exception | None] = []
    for _ in range(n):
        try:
            await limiter.acquire(key)
            results.append(None)
        except Exception as exc:  # noqa: BLE001 — collect, don't rethrow
            results.append(exc)
    return results


# ── Scenario A: hypothetical generous plan ────────────────────────


async def test_scenario_a_5min_cap_500_holds() -> None:
    """500 requests inside one 5-min window must all be admitted; 501st blocked."""
    limiter = RateLimiter(daily_limit=100_000, five_min_limit=500)

    # 500 admissions are expected
    results = await _drain(limiter, 500, category_cap=1_000_000)
    assert all(r is None for r in results), "first 500 must be admitted"

    # The very next request has to either block (wait > 0) or — under
    # fail_fast — raise RateLimitExhaustedError. Confirm the limiter sees
    # the window as full.
    assert len(limiter._5min_window) == 500
    wait = limiter._wait_time_for_global_limits()
    assert wait > 0, f"5-min cap not enforced at 500 (wait={wait:.1f}s)"


async def test_override_above_5000_still_hits_hard_cap() -> None:
    """An oversized attempted limit cannot authorize request 5,001."""
    from brsapi.rate_limiter import RateLimitExhaustedError

    limiter = RateLimiter(daily_limit=10_000, five_min_limit=100_000, fail_fast=True)
    results = await _drain(limiter, 5_000, category_cap=1_000_000)
    assert all(r is None for r in results)
    assert limiter._daily_count == 5_000
    with pytest.raises(RateLimitExhaustedError, match="5000/5000"):
        await limiter.acquire("codal")
    assert 0 < limiter._wait_time_for_global_limits() < 24 * 3600 + 60


async def test_lower_daily_limit_still_applies() -> None:
    from brsapi.rate_limiter import RateLimitExhaustedError

    limiter = RateLimiter(daily_limit=1_500, five_min_limit=100_000, fail_fast=True)
    results = await _drain(limiter, 1_500, category_cap=1_000_000)
    assert all(r is None for r in results)
    with pytest.raises(RateLimitExhaustedError, match="1500/1500"):
        await limiter.acquire("codal")


async def test_scenario_b_status_snapshot_at_500_in_5min() -> None:
    """At 500/1000 in a 5-min window, the dashboard status must report 50% used."""
    limiter = RateLimiter(daily_limit=100_000, five_min_limit=1_000)
    await _drain(limiter, 500, category_cap=1_000_000)

    status = limiter.status()
    assert status["global"]["5min_count"] == 500
    assert status["global"]["5min_limit"] == 1_000
    assert status["global"]["5min_used_pct"] == 50.0
    # Daily counter untouched (we never used it).
    assert status["global"]["daily_count"] == 500


async def test_scenario_b_status_snapshot_at_4000_in_day() -> None:
    """At 1,500/1,500 in a day, dashboard must report 100% used."""
    limiter = RateLimiter(daily_limit=1_500, five_min_limit=100_000)
    await _drain(limiter, 1_500, category_cap=1_000_000)

    status = limiter.status()
    assert status["global"]["daily_count"] == 1_500
    assert status["global"]["daily_used_pct"] == 100.0
    assert status["global"]["daily_remaining"] == 0
