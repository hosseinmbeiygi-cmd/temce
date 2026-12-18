"""Unit tests for :class:`apps.worker.idempotency.IdempotencyStore`.

Covers the safety contract the executor relies on:

  * ``begin`` is atomic — two concurrent callers see exactly one ``True``.
  * ``record`` persists the outcome under the same key, refreshes the TTL.
  * ``lookup`` returns the recorded outcome so retries can replay.
  * ``release`` opens the slot for a fresh run (operator manual retries).
  * Already-running reservations are *not* replayed (treated as busy).
  * Redis failure → falls back to the in-memory store with the same
    contract.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from apps.worker.idempotency import (
    IdempotencyState,
    IdempotencyStore,
    make_idempotency_key,
)
from tests.unit.worker.conftest import FakeRedis

# ── atomic begin / claim ─────────────────────────────────────


@pytest.mark.asyncio
async def test_begin_claims_key_atomically() -> None:
    fake_redis = FakeRedis()
    store = IdempotencyStore(client=fake_redis, default_ttl=120)
    assert await store.begin("quotes:window:20260101") is True
    # Second caller finds the slot occupied.
    assert await store.begin("quotes:window:20260101") is False


@pytest.mark.asyncio
async def test_concurrent_begin_only_one_winner() -> None:
    """20 concurrent begins on the same key — exactly one wins."""
    fake_redis = FakeRedis()
    store = IdempotencyStore(client=fake_redis, default_ttl=120)
    results = await asyncio.gather(
        *(store.begin("quotes:window:20260101") for _ in range(20))
    )
    assert sum(1 for r in results if r) == 1


# ── record / lookup round-trip ──────────────────────────────


@pytest.mark.asyncio
async def test_record_then_lookup_returns_outcome() -> None:
    fake_redis = FakeRedis()
    store = IdempotencyStore(client=fake_redis, default_ttl=120)
    await store.begin("quotes:window:20260101")

    outcome = await store.record(
        "quotes:window:20260101",
        IdempotencyState.SUCCEEDED,
        data={"ingested": 12, "symbols": 800},
    )
    assert outcome.state == IdempotencyState.SUCCEEDED
    assert outcome.data == {"ingested": 12, "symbols": 800}

    replay = await store.lookup("quotes:window:20260101")
    assert replay is not None
    assert replay.state == IdempotencyState.SUCCEEDED
    assert replay.data["ingested"] == 12


@pytest.mark.asyncio
async def test_record_rejects_in_progress_state() -> None:
    fake_redis = FakeRedis()
    store = IdempotencyStore(client=fake_redis, default_ttl=120)
    await store.begin("k")
    with pytest.raises(ValueError):
        await store.record("k", IdempotencyState.IN_PROGRESS)


@pytest.mark.asyncio
async def test_in_progress_reservation_not_replayed() -> None:
    """A reservation that never recorded a terminal state must look 'not yet
    present' to a fresh caller — otherwise a crashed worker would silence
    retries forever."""
    fake_redis = FakeRedis()
    store = IdempotencyStore(client=fake_redis, default_ttl=120)
    await store.begin("k")
    assert await store.lookup("k") is None


# ── TTL behaviour ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_ttl_expires_reservation() -> None:
    """After the TTL elapses the slot is reclaimable.

    Redis treats ``EX 0`` as 'no expiry', so the actual store clamps
    sub-second TTLs up to ``1s``; the test uses a 1s TTL and a small
    sleep to verify the same behaviour via the FakeRedis.
    """
    fake_redis = FakeRedis()
    store = IdempotencyStore(client=fake_redis, default_ttl=1)
    assert await store.begin("k", ttl=0.05) is True
    # Sleep past the clamped (1s) TTL.
    await asyncio.sleep(1.1)
    assert await store.begin("k", ttl=0.05) is True


@pytest.mark.asyncio
async def test_record_refreshes_ttl_on_success() -> None:
    fake_redis = FakeRedis()
    store = IdempotencyStore(client=fake_redis, default_ttl=60)
    await store.begin("k")
    await store.record("k", IdempotencyState.SUCCEEDED, data={"x": 1})
    # The ``set`` enforces an ``ex`` argument — inspect directly.
    stored, expires_at = fake_redis.kv["idem:job:k"]
    assert stored is not None
    assert expires_at is not None
    remaining = expires_at - time.monotonic()
    assert remaining > 30


# ── release path ─────────────────────────────────────────────


@pytest.mark.asyncio
async def test_release_lets_new_run_begin() -> None:
    fake_redis = FakeRedis()
    store = IdempotencyStore(client=fake_redis, default_ttl=300)
    await store.begin("k")
    assert await store.begin("k") is False
    assert await store.release("k") is True
    assert await store.begin("k") is True


@pytest.mark.asyncio
async def test_release_returns_false_for_unknown_key() -> None:
    fake_redis = FakeRedis()
    store = IdempotencyStore(client=fake_redis, default_ttl=60)
    assert await store.release("never-seen") is False


# ── fallback when redis is broken ────────────────────────────


@pytest.mark.asyncio
async def test_in_memory_fallback_when_redis_eval_fails() -> None:
    class BrokenRedis:
        async def set(self, *args: object, **kwargs: object) -> object:
            raise RuntimeError("redis off")

        async def get(self, *args: object, **kwargs: object) -> object:
            raise RuntimeError("redis off")

        async def delete(self, *args: object, **kwargs: object) -> object:
            raise RuntimeError("redis off")

    store = IdempotencyStore(
        client=BrokenRedis(),  # type: ignore[arg-type]
        default_ttl=120,
    )
    assert await store.begin("k") is True
    assert await store.begin("k") is False
    await store.record("k", IdempotencyState.SUCCEEDED, data={"v": 1})
    replay = await store.lookup("k")
    assert replay is not None
    assert replay.state == IdempotencyState.SUCCEEDED
    assert replay.data["v"] == 1


# ── make_idempotency_key stability ───────────────────────────


def test_make_idempotency_key_is_stable_across_runs() -> None:
    a = make_idempotency_key(
        job_name="MarketSync.Quotes",
        params={"symbols": ["X", "Y"], "limit": 10},
        window="20260101T0902",
    )
    b = make_idempotency_key(
        job_name="MarketSync.Quotes",
        params={"limit": 10, "symbols": ["X", "Y"]},  # different order
        window="20260101T0902",
    )
    assert a == b


def test_make_idempotency_key_differs_on_window() -> None:
    a = make_idempotency_key(
        job_name="MarketSync.Quotes", params={"x": 1}, window="20260101T0902"
    )
    b = make_idempotency_key(
        job_name="MarketSync.Quotes", params={"x": 1}, window="20260101T0904"
    )
    assert a != b
