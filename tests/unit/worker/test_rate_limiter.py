"""Unit tests for :class:`apps.worker.rate_limiter.ProviderRateLimiter`.

Covers:
  * Token bucket semantics — capacity is the burst budget, refill rate is
    the long-run ceiling.
  * Per-key isolation — two providers do not share a bucket.
  * Blocking wait — callers can wait for a token instead of bailing.
  * Redis fallback — when the backend is unreachable, the in-memory bucket
    still protects the worker.
  * Concurrency — two callers cannot both consume the last token at the
    same instant.
"""

from __future__ import annotations

import asyncio

import pytest

from apps.worker.rate_limiter import BucketSpec, ProviderRateLimiter, RateLimitedError
from tests.unit.worker.conftest import FakeRedis, ManualClock

# ── Token bucket semantics ───────────────────────────────────


@pytest.mark.asyncio
async def test_allows_up_to_capacity_then_blocks() -> None:
    limiter = ProviderRateLimiter(
        client=FakeRedis(),
        default_spec=BucketSpec(capacity=3, refill_per_second=0.001),
    )

    # First three should pass (full bucket).
    assert await limiter.acquire("tsetmc", blocking=False) is True
    assert await limiter.acquire("tsetmc", blocking=False) is True
    assert await limiter.acquire("tsetmc", blocking=False) is True
    # Fourth fails — bucket is empty.
    assert await limiter.acquire("tsetmc", blocking=False) is False


@pytest.mark.asyncio
async def test_per_key_independence() -> None:
    limiter = ProviderRateLimiter(
        client=FakeRedis(),
        default_spec=BucketSpec(capacity=1, refill_per_second=0.001),
    )

    assert await limiter.acquire("tsetmc", blocking=False) is True
    assert await limiter.acquire("codal", blocking=False) is True
    # Both buckets are empty — same behaviour isolated per key.
    assert await limiter.acquire("tsetmc", blocking=False) is False
    assert await limiter.acquire("codal", blocking=False) is False


@pytest.mark.asyncio
async def test_blocking_returns_false_after_timeout() -> None:
    fake_redis = FakeRedis()
    fake_redis.kv["rl:provider:tsetmc"] = (0.0, None)
    limiter = ProviderRateLimiter(
        client=fake_redis,
        clock=ManualClock(),
        default_spec=BucketSpec(capacity=1, refill_per_second=0.0),
    )
    assert await limiter.acquire(
        "tsetmc", blocking=True, max_wait_seconds=0.05
    ) is False


@pytest.mark.asyncio
async def test_blocking_returns_true_when_refilled() -> None:
    """Mid-wait refill (synthesised by pre-priming the bucket) →
    blocking call resolves True."""
    fake_redis = FakeRedis()
    fake_redis.kv["rl:provider:tsetmc"] = (0.0, None)
    clock = ManualClock()
    limiter = ProviderRateLimiter(
        client=fake_redis,
        clock=clock,
        default_spec=BucketSpec(capacity=1, refill_per_second=10.0),
    )

    async def refill_after_delay() -> None:
        await asyncio.sleep(0.02)
        clock.advance(0.5)
        fake_redis.kv["rl:provider:tsetmc"] = (1.0, None)

    asyncio.create_task(refill_after_delay())
    assert await limiter.acquire(
        "tsetmc", blocking=True, max_wait_seconds=1.0
    ) is True


# ── In-memory fallback ───────────────────────────────────────


@pytest.mark.asyncio
async def test_in_memory_fallback_when_redis_unavailable() -> None:
    class FailingRedis:
        async def eval(self, *args: object, **kwargs: object) -> object:
            raise RuntimeError("redis off")

    limiter = ProviderRateLimiter(
        client=FailingRedis(),  # type: ignore[arg-type]
        default_spec=BucketSpec(capacity=2, refill_per_second=0.001),
    )

    assert await limiter.acquire("tsetmc", blocking=False) is True
    assert await limiter.acquire("tsetmc", blocking=False) is True
    assert await limiter.acquire("tsetmc", blocking=False) is False


# ── Concurrency safety ───────────────────────────────────────


@pytest.mark.asyncio
async def test_concurrent_acquires_do_not_double_consume_last_token() -> None:
    """20 concurrent acquires against a capacity-5 bucket must permit
    exactly 5 successes — not more, not fewer — even when their order
    is interleaved on the event loop."""

    fake_redis = FakeRedis()
    limiter = ProviderRateLimiter(
        client=fake_redis,
        default_spec=BucketSpec(capacity=5, refill_per_second=0.0),
    )

    results = await asyncio.gather(
        *(limiter.acquire("tsetmc", blocking=False) for _ in range(20))
    )
    assert sum(1 for r in results if r) == 5


# ── Configure override ───────────────────────────────────────


@pytest.mark.asyncio
async def test_configure_overrides_default_spec() -> None:
    limiter = ProviderRateLimiter(
        client=FakeRedis(),
        default_spec=BucketSpec(capacity=1, refill_per_second=0.0),
    )
    limiter.configure("tsetmc", BucketSpec(capacity=3, refill_per_second=0.0))

    assert await limiter.acquire("tsetmc", blocking=False) is True
    assert await limiter.acquire("tsetmc", blocking=False) is True
    assert await limiter.acquire("tsetmc", blocking=False) is True
    assert await limiter.acquire("tsetmc", blocking=False) is False


# ── RateLimitedError carries the provider name ───────────────


def test_rate_limited_error_carries_provider_name() -> None:
    err = RateLimitedError("tsetmc")
    assert "tsetmc" in str(err)
