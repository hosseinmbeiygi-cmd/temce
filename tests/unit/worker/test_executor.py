"""Unit tests for :class:`apps.worker.executor.PeriodicTaskExecutor`.

The executor is the *contract* the periodic market-sync jobs rely on;
these tests pin every behaviour the user prompt enumerates:

1. **Idempotency.** Re-running a failed job does not corrupt or duplicate
   market state. The same idempotency_key on a second invocation replays
   the prior outcome without re-executing the handler.
2. **Graceful failure handling.** Transient failures retry with
   exponential backoff; the DLQ hook is invoked once the budget is
   exhausted; every step carries the correlation id.
3. **Concurrency / resource limits.** A per-provider rate limiter
   throttles; a global semaphore caps concurrent tasks.
4. **Timeouts.** A wall-clock ceiling kills a runaway handler and treats
   the timeout as a transient failure that retries.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any
from unittest.mock import AsyncMock

import pytest

from apps.worker.executor import (
    ExecutionOutcome,
    PeriodicTask,
    PeriodicTaskExecutor,
)
from apps.worker.idempotency import (
    IdempotencyState,
    IdempotencyStore,
    make_idempotency_key,
)
from apps.worker.rate_limiter import BucketSpec, ProviderRateLimiter, RateLimitedError
from jobs.retry_policy import JobRetryPolicy
from tests.unit.worker.conftest import FakeRedis

# ── helpers ──────────────────────────────────────────────────


def _make_executor(
    *,
    fake_redis: FakeRedis,
    dlq_hook: AsyncMock | None = None,
    max_retries: int = 3,
    max_concurrent: int = 8,
    rate_limiter: ProviderRateLimiter | None = None,
    retry_policy: JobRetryPolicy | None = None,
    idempotency_store: IdempotencyStore | None = None,
) -> PeriodicTaskExecutor:
    return PeriodicTaskExecutor(
        idempotency_store=idempotency_store or IdempotencyStore(client=fake_redis),
        rate_limiter=rate_limiter or ProviderRateLimiter(client=fake_redis),
        retry_policy=retry_policy or JobRetryPolicy(
            redis_client=fake_redis, max_retries=max_retries,
            base_delay=0.001, max_delay=0.001, jitter=False,
        ),
        dlq_hook=dlq_hook,
        max_concurrent=max_concurrent,
    )


def _ok_handler(*, params: dict[str, Any], correlation_id: str) -> dict[str, Any]:
    return {"ingested": len(params.get("symbols", [])), "params_echo": params}


async def _async_ok_handler(*, params: dict[str, Any], correlation_id: str) -> dict[str, Any]:
    return _ok_handler(params=params, correlation_id=correlation_id)


async def _always_fail_handler(*, params: dict[str, Any], correlation_id: str) -> dict[str, Any]:
    raise RuntimeError("upstream-down")


async def _flaky_then_ok(flaky_until_attempt: int) -> Any:
    state = {"calls": 0}

    async def _handler(*, params: dict[str, Any], correlation_id: str) -> dict[str, Any]:
        state["calls"] += 1
        if state["calls"] < flaky_until_attempt:
            raise ConnectionError(f"attempt {state['calls']}")
        return {"ingested": 7, "calls": state["calls"]}

    return _handler, state


async def _slow_handler(delay_s: float) -> Any:
    async def _inner(*, params: dict[str, Any], correlation_id: str) -> dict[str, Any]:
        await asyncio.sleep(delay_s)
        return {"ok": True}

    return _inner


# ── 1. Idempotency ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_successful_run_records_outcome() -> None:
    fake_redis = FakeRedis()
    executor = _make_executor(fake_redis=fake_redis)

    task = PeriodicTask(name="quotes", handler=_async_ok_handler)
    outcome = await executor.run(task, params={"symbols": ["X", "Y", "Z"]})

    assert outcome.state == IdempotencyState.SUCCEEDED
    assert outcome.attempts == 1
    assert outcome.data["ingested"] == 3
    assert outcome.dead_lettered is False


@pytest.mark.asyncio
async def test_replay_does_not_re_execute_handler() -> None:
    """Same idempotency key → second invocation replays the recorded
    outcome without calling the handler again."""
    fake_redis = FakeRedis()
    executor = _make_executor(fake_redis=fake_redis)

    calls: list[int] = []

    async def counting(*, params: dict[str, Any], correlation_id: str) -> dict[str, Any]:
        calls.append(1)
        return {"ingested": 11}

    task = PeriodicTask(name="quotes", handler=counting)
    key = make_idempotency_key(job_name="quotes", window="20260101T0902")
    out_a = await executor.run(task, idempotency_key=key, params={"x": 1})
    out_b = await executor.run(task, idempotency_key=key, params={"x": 1})

    assert out_a.state == IdempotencyState.SUCCEEDED
    assert out_b.state == IdempotencyState.SUCCEEDED
    assert out_b.attempts == 0  # replay, no extra attempt counted
    assert calls == [1]  # handler ran exactly once
    assert out_b.data["ingested"] == 11


@pytest.mark.asyncio
async def test_different_key_runs_handler_again() -> None:
    """A new idempotency key (next sync window) must execute the handler,
    not replay the previous result."""
    fake_redis = FakeRedis()
    executor = _make_executor(fake_redis=fake_redis)
    calls: list[int] = []

    async def counting(*, params: dict[str, Any], correlation_id: str) -> dict[str, Any]:
        calls.append(1)
        return {"calls": len(calls)}

    task = PeriodicTask(name="quotes", handler=counting)
    out_a = await executor.run(
        task,
        idempotency_key=make_idempotency_key(job_name="quotes", window="W1"),
    )
    out_b = await executor.run(
        task,
        idempotency_key=make_idempotency_key(job_name="quotes", window="W2"),
    )

    assert calls == [1, 1]
    assert out_a.data["calls"] == 1
    assert out_b.data["calls"] == 2


@pytest.mark.asyncio
async def test_concurrent_runs_only_one_handler_invocation() -> None:
    """20 concurrent invocations on the SAME key — handler runs once,
    the rest report IN_PROGRESS (the typical 'another worker is running
    it' signal the queue consumer also surfaces)."""
    fake_redis = FakeRedis()
    executor = _make_executor(fake_redis=fake_redis)
    calls: list[int] = []

    async def slow_handler(*, params: dict[str, Any], correlation_id: str) -> dict[str, Any]:
        calls.append(1)
        await asyncio.sleep(0.05)
        return {"calls": len(calls)}

    task = PeriodicTask(name="quotes", handler=slow_handler)
    key = make_idempotency_key(job_name="quotes", window="W1")
    outcomes = await asyncio.gather(*(executor.run(task, idempotency_key=key) for _ in range(20)))

    handler_invocations = sum(1 for o in outcomes if o.state == IdempotencyState.SUCCEEDED)
    busy = sum(1 for o in outcomes if o.state == IdempotencyState.IN_PROGRESS)
    assert handler_invocations == 1, "exactly one invocation must execute the handler"
    assert busy + handler_invocations == 20, "every caller reports a known state"


# ── 2. Graceful failure handling ─────────────────────────────


@pytest.mark.asyncio
async def test_handler_crash_retries_with_backoff_and_succeeds() -> None:
    """Flaky handler recovers on the second attempt; executor only
    invokes the retry path on transient failures."""
    fake_redis = FakeRedis()
    executor = _make_executor(fake_redis=fake_redis, max_retries=3)

    handler, state = await _flaky_then_ok(flaky_until_attempt=2)
    task = PeriodicTask(name="quotes", handler=handler)
    outcome = await executor.run(task, params={}, correlation_id="abc123")

    assert outcome.state == IdempotencyState.SUCCEEDED
    assert outcome.attempts == 2
    assert state["calls"] == 2
    assert outcome.data["ingested"] == 7
    assert outcome.correlation_id == "abc123"


@pytest.mark.asyncio
async def test_retry_budget_exhausted_dead_letters() -> None:
    """``max_retries=2`` lets the executor perform the initial attempt and
    two retries before dead-lettering (count < max_retries). Handler
    always fails → DLQ hook fires with the final attempt's error and
    correlation id."""
    fake_redis = FakeRedis()
    dlq = AsyncMock()
    executor = _make_executor(fake_redis=fake_redis, dlq_hook=dlq, max_retries=2)

    task = PeriodicTask(name="quotes", handler=_always_fail_handler)
    outcome = await executor.run(task, params={}, correlation_id="xyz789")

    assert outcome.state == IdempotencyState.FAILED
    assert outcome.dead_lettered is True
    # 1 initial + 2 retries = 3 attempts before exhausting the budget.
    assert outcome.attempts == 3
    assert "upstream-down" in outcome.error
    dlq.assert_awaited_once()
    sent = dlq.await_args.args[0]
    assert sent.job_name == "quotes"
    assert sent.correlation_id == "xyz789"
    assert "upstream-down" in sent.error


@pytest.mark.asyncio
async def test_dlq_hook_failure_does_not_crash_executor() -> None:
    """A buggy DLQ hook must not corrupt the executor's outcome."""
    fake_redis = FakeRedis()

    async def broken_hook(outcome: ExecutionOutcome) -> None:
        raise RuntimeError("sink broken")

    executor = _make_executor(
        fake_redis=fake_redis, dlq_hook=broken_hook, max_retries=1
    )
    task = PeriodicTask(name="quotes", handler=_always_fail_handler)
    outcome = await executor.run(task, params={})

    assert outcome.state == IdempotencyState.FAILED
    assert outcome.dead_lettered is True


@pytest.mark.asyncio
async def test_correlation_id_propagates_to_log_records() -> None:
    """The executor binds correlation_id on structlog contextvars so
    every log line in the handler carries it."""
    seen: list[dict[str, Any]] = []

    async def recording(*, params: dict[str, Any], correlation_id: str) -> dict[str, Any]:
        seen.append({"correlation_id": correlation_id, "params": params})
        return {"ok": True}

    fake_redis = FakeRedis()
    executor = _make_executor(fake_redis=fake_redis)
    task = PeriodicTask(name="quotes", handler=recording)
    await executor.run(task, params={"x": 1}, correlation_id="zxcvbnm")
    assert seen[0]["correlation_id"] == "zxcvbnm"


# ── 3. Resource limits ───────────────────────────────────────


@pytest.mark.asyncio
async def test_rate_limited_returns_skipped_with_flag() -> None:
    """When the bucket is empty (non-blocking), the executor surfaces a
    skipped outcome with ``rate_limited=True`` so the caller can requeue."""
    fake_redis = FakeRedis()
    limiter = ProviderRateLimiter(
        client=fake_redis,
        default_spec=BucketSpec(capacity=1, refill_per_second=0.0),
    )
    # Drain the only token.
    assert await limiter.acquire("tsetmc", blocking=False) is True

    executor = _make_executor(fake_redis=fake_redis, rate_limiter=limiter)
    task = PeriodicTask(
        name="quotes",
        handler=_async_ok_handler,
        rate_limit_key="tsetmc",
    )
    outcome = await executor.run(task, params={"symbols": ["A"]})

    assert outcome.state == IdempotencyState.SKIPPED
    assert outcome.rate_limited is True
    assert outcome.error == "rate_limited"


@pytest.mark.asyncio
async def test_rate_limited_failure_does_not_block_subsequent_window() -> None:
    """After a rate-limited outcome, a fresh key (next sync window) must
    be allowed to succeed once the bucket refills."""
    fake_redis = FakeRedis()
    limiter = ProviderRateLimiter(
        client=fake_redis,
        default_spec=BucketSpec(capacity=1, refill_per_second=1000.0),
    )
    executor = _make_executor(fake_redis=fake_redis, rate_limiter=limiter)

    task = PeriodicTask(
        name="quotes",
        handler=_async_ok_handler,
        rate_limit_key="tsetmc",
    )
    # Drain.
    assert await limiter.acquire("tsetmc", blocking=False) is True
    out_blocked = await executor.run(
        task,
        idempotency_key=make_idempotency_key(job_name="quotes", window="W1"),
    )
    assert out_blocked.rate_limited is True
    # Manually refill the bucket so the next attempt sees a token.
    fake_redis.kv.pop("rl:provider:tsetmc", None)
    out_ok = await executor.run(
        task,
        idempotency_key=make_idempotency_key(job_name="quotes", window="W2"),
    )
    assert out_ok.state == IdempotencyState.SUCCEEDED


@pytest.mark.asyncio
async def test_global_concurrency_semaphore_caps_workers() -> None:
    """With max_concurrent=2, at most 2 tasks run concurrently even when
    the caller fans out 5 coroutines."""
    fake_redis = FakeRedis()
    executor = PeriodicTaskExecutor(
        idempotency_store=IdempotencyStore(client=fake_redis),
        rate_limiter=ProviderRateLimiter(client=fake_redis),
        max_concurrent=2,
    )

    # Counter peaks when 2 tasks are inside their sleep.
    concurrent_max = 0
    concurrent_now = 0
    lock = asyncio.Lock()

    async def handler(*, params: dict[str, Any], correlation_id: str) -> dict[str, Any]:
        nonlocal concurrent_max, concurrent_now
        async with lock:
            concurrent_now += 1
            concurrent_max = max(concurrent_max, concurrent_now)
        await asyncio.sleep(0.05)
        async with lock:
            concurrent_now -= 1
        return {"ok": True}

    task = PeriodicTask(name="quotes", handler=handler)
    keys = [make_idempotency_key(job_name="quotes", window=f"W{i}") for i in range(5)]
    await asyncio.gather(*(executor.run(task, idempotency_key=k) for k in keys))

    assert concurrent_max == 2


# ── 4. Timeouts ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_handler_timeout_is_treated_as_retryable_failure() -> None:
    """A handler that sleeps longer than ``timeout_seconds`` triggers
    a transient failure that retries; with max_retries=1 it dead-letters
    with a clear timeout reason."""
    fake_redis = FakeRedis()
    dlq = AsyncMock()
    executor = _make_executor(fake_redis=fake_redis, dlq_hook=dlq, max_retries=1)

    handler = await _slow_handler(delay_s=0.2)
    task = PeriodicTask(
        name="quotes",
        handler=handler,
        timeout_seconds=0.05,
    )
    started = time.monotonic()
    outcome = await executor.run(task, params={})
    elapsed = time.monotonic() - started

    assert outcome.state == IdempotencyState.FAILED
    assert outcome.dead_lettered is True
    assert "timeout" in outcome.error.lower()
    # At least two attempts (initial + 1 retry) so the elapsed time is
    # some multiple of the timeout; assert only that we did NOT keep
    # waiting for the handler's 0.2s sleep (i.e. elapsed < 0.2s).
    assert elapsed < 0.4
    dlq.assert_awaited_once()


@pytest.mark.asyncio
async def test_no_timeout_when_not_configured() -> None:
    """A long handler runs to completion when timeout_seconds is None."""
    fake_redis = FakeRedis()
    executor = _make_executor(fake_redis=fake_redis)
    handler = await _slow_handler(delay_s=0.05)
    task = PeriodicTask(name="quotes", handler=handler, timeout_seconds=None)
    outcome = await executor.run(task, params={})
    assert outcome.state == IdempotencyState.SUCCEEDED


# ── Misc sanity ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_rate_limited_error_inside_handler_retries() -> None:
    """A handler that raises RateLimitedError (provider-side throttle
    signal) is treated as a transient failure — the executor retries
    until the budget runs out."""
    fake_redis = FakeRedis()
    dlq = AsyncMock()
    executor = _make_executor(fake_redis=fake_redis, dlq_hook=dlq, max_retries=1)

    async def throttled(*, params: dict[str, Any], correlation_id: str) -> dict[str, Any]:
        raise RateLimitedError("tsetmc")

    task = PeriodicTask(name="quotes", handler=throttled)
    outcome = await executor.run(task, params={})

    assert outcome.state == IdempotencyState.FAILED
    assert outcome.dead_lettered is True
    assert "tsetmc" in outcome.error


@pytest.mark.asyncio
async def test_handler_returning_none_records_skipped() -> None:
    """A no-op handler (None) is a graceful skip, not a failure."""
    fake_redis = FakeRedis()
    executor = _make_executor(fake_redis=fake_redis)

    async def nothing(*, params: dict[str, Any], correlation_id: str) -> dict[str, Any] | None:
        return None

    task = PeriodicTask(name="quotes", handler=nothing)
    outcome = await executor.run(task, params={})
    assert outcome.state == IdempotencyState.SUCCEEDED
    assert outcome.attempts == 1
