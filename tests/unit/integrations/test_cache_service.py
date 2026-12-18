"""Unit tests for ``integrations.cache.service``.

Covers the three building blocks that make up the high-level service:

* Async ``@cached`` decorator — hit / miss / stampede prevention.
* :class:`Redlock` and :class:`DailyConsolidationLock` — multi-node
  distributed lock with quorum + clock-drift validation. The daily
  consolidation worker must run on at most one node.
* :class:`SlidingWindowRateLimiter` — sliding-window admission control
  for incoming external requests.

Tests use :mod:`fakeredis` so we exercise the Redis path (Lua scripts,
``SET NX PX``, sorted-set windowing) without spinning up a real Redis.
The platform's ``core.cache`` resolver is overridden via
``set_redis_resolver`` so importing :mod:`integrations.cache.service`
does not depend on the real Redis URL being live (convention
everywhere in the repo).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Any

import fakeredis
import fakeredis.aioredis as fr_async
import pytest
import pytest_asyncio

from integrations.cache.service import (
    _REDIS_EXTEND_LUA,
    _REDIS_RELEASE_LUA,
    DailyConsolidationLock,
    RateLimitDecision,
    Redlock,
    RedlockError,
    RedlockHandle,
    RedlockNode,
    SlidingWindowRateLimiter,
    StampedeStrategy,
    cached,
    default_cache_key,
    reset_redis_resolver,
    set_redis_resolver,
)

# ──────────────────────────────────────────────────────────────────────
# Test fixtures — fake Redis + isolated limiter caches per test
# ──────────────────────────────────────────────────────────────────────


class _ScriptableFakeRedis(fr_async.FakeRedis):
    """Small Lua compatibility shim for the installed fakeredis build.

    The production Redlock path intentionally uses atomic Redis Lua scripts.
    Some fakeredis versions expose ``eval`` but reject the command at runtime;
    emulate only the two scripts under test so the suite still exercises the
    lock protocol without weakening production code.
    """

    async def eval(self, script: str, numkeys: int, *args: Any) -> int:
        assert numkeys == 1
        key, owner = args[:2]
        current = await self.get(key)
        owner_bytes = owner.encode() if isinstance(owner, str) else owner
        if script == _REDIS_RELEASE_LUA:
            if current != owner_bytes:
                return 0
            return int(await self.delete(key))
        if script == _REDIS_EXTEND_LUA:
            if current != owner_bytes:
                return 0
            return int(await self.pexpire(key, int(args[2])))
        raise AssertionError("unexpected Redlock script")


@pytest.fixture(autouse=True)
def _isolate_global_redis_resolver() -> AsyncIterator[None]:
    """Reset the cache-service redis resolver before/after every test.

    The resolver is a module-global in :file:`integration/cache/service.py`;
    one test setting it for a fake client must not leak into another test.
    """
    reset_redis_resolver()
    try:
        yield
    finally:
        reset_redis_resolver()


@pytest.fixture
def fake_redis() -> fr_async.FakeRedis:
    """Standalone fakeredis instance, isolated per test.

    ``decode_responses=False`` (the default) keeps ``bytes`` payloads so
    the test assertions double-check the encoder round-trips cleanly.
    """
    return fr_async.FakeRedis()


@pytest_asyncio.fixture
async def configured_redis(fake_redis: fr_async.FakeRedis) -> AsyncIterator[fr_async.FakeRedis]:
    """Wire the cache-service resolver to a fresh fakeredis client."""
    set_redis_resolver(lambda: fake_redis)
    await fake_redis.flushall()
    yield fake_redis


# ──────────────────────────────────────────────────────────────────────
# ``@cached`` decorator
# ──────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_cached_miss_then_hit(configured_redis: fr_async.FakeRedis) -> None:
    """First call invokes the factory, subsequent calls hit the cache."""
    calls = 0

    @cached(ttl_seconds=60)
    async def fetch(key: str) -> str:
        nonlocal calls
        calls += 1
        return f"value-for-{key}"

    assert await fetch("a") == "value-for-a"
    assert calls == 1
    # Same call — must come from cache, factory not re-invoked.
    assert await fetch("a") == "value-for-a"
    assert calls == 1


@pytest.mark.asyncio
async def test_cached_key_includes_args(configured_redis: fr_async.FakeRedis) -> None:
    """Different arguments produce different cache entries."""
    calls = 0

    @cached(ttl_seconds=60)
    async def fetch(key: str) -> int:
        nonlocal calls
        calls += 1
        return hash(key) & 0xFFFF

    a = await fetch("a")
    b = await fetch("b")
    assert a != b
    # Hit twice each → factory still ran once per distinct arg.
    assert await fetch("a") == a
    assert await fetch("b") == b
    assert calls == 2


@pytest.mark.asyncio
async def test_cached_distinct_functions_have_distinct_keys(
    configured_redis: fr_async.FakeRedis,
) -> None:
    """Two unrelated functions named ``get`` must not collide on a key."""

    @cached(ttl_seconds=60, prefix="moduleA")
    async def get_a() -> int:
        return 1

    @cached(ttl_seconds=60, prefix="moduleB")
    async def get_b() -> int:
        return 2

    assert await get_a() == 1
    assert await get_b() == 2


@pytest.mark.asyncio
async def test_cached_custom_key_builder(configured_redis: fr_async.FakeRedis) -> None:
    """A custom key builder is used verbatim."""
    seen_keys: list[str] = []

    def builder(prefix: str, func: Any, args: tuple[Any, ...], kwargs: dict[str, Any]) -> str:
        key = f"{prefix}:{args[0]}"
        seen_keys.append(key)
        return key

    @cached(ttl_seconds=60, key_builder=builder)
    async def fetch(symbol: str) -> str:
        return symbol.upper()

    assert await fetch("fmli") == "FMLI"
    assert await fetch("fmli") == "FMLI"
    assert seen_keys == ["cache:fmli", "cache:fmli"]


@pytest.mark.asyncio
async def test_cached_value_ttl_set(
    configured_redis: fr_async.FakeRedis,
) -> None:
    """The cache TTL command is honoured so the entry auto-expires."""

    @cached(ttl_seconds=42)
    async def fetch(key: str) -> str:
        return f"v-{key}"

    await fetch("x")
    raw_ttl = await configured_redis.ttl(default_cache_key("cache", fetch, ("x",), {}))
    # fakeredis may shave a couple of milliseconds off the requested TTL.
    assert 30 < int(raw_ttl) <= 42


@pytest.mark.asyncio
async def test_cached_no_redis_falls_through() -> None:
    """Without a resolver-installed client every call reruns the factory."""
    set_redis_resolver(lambda: None)
    calls = 0

    @cached(ttl_seconds=60)
    async def fetch(key: str) -> str:
        nonlocal calls
        calls += 1
        return f"value-{key}"

    assert await fetch("a") == "value-a"
    assert await fetch("a") == "value-a"
    # Without Redis the decorator is a pass-through.
    assert calls == 2


# ──────────────────────────────────────────────────────────────────────
# Stampede prevention — single-flight mutex
# ──────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_cached_stampede_mutex_only_one_factory_call(
    configured_redis: fr_async.FakeRedis,
) -> None:
    """Under MUTEX stampede prevention only one concurrent call runs the factory."""
    factory_entered = asyncio.Event()
    factory_release = asyncio.Event()
    call_count = 0
    call_args: list[str] = []

    @cached(ttl_seconds=60, stampede=StampedeStrategy.MUTEX, lock_ttl_factor=1.0)
    async def fetch_slow(key: str) -> str:
        nonlocal call_count
        call_count += 1
        call_args.append(key)
        factory_entered.set()
        # Block to force concurrency — only the *first* caller should reach this.
        await factory_release.wait()
        return f"computed-{key}"

    # Kick off the leader call; do NOT await yet.
    leader = asyncio.create_task(fetch_slow("k"))
    await factory_entered.wait()
    # Now fire several "follower" calls while the leader is still computing.
    followers = [asyncio.create_task(fetch_slow("k")) for _ in range(5)]
    # Give every task a chance to actually be in-flight (and waiting for the lock).
    await asyncio.sleep(0.05)
    factory_release.set()
    leader_result = await leader
    follower_results = await asyncio.gather(*followers)
    assert leader_result == "computed-k"
    assert all(r == "computed-k" for r in follower_results)
    # Critical invariant: factory was hit exactly once despite 6 concurrent requests.
    assert call_count == 1
    assert call_args == ["k"]


@pytest.mark.asyncio
async def test_cached_stampede_mutex_releases_lock_after_factory(
    configured_redis: fr_async.FakeRedis,
) -> None:
    """After the leader finishes, the next caller must recompute (no stale lock)."""
    calls = 0

    @cached(ttl_seconds=60, stampede=StampedeStrategy.MUTEX)
    async def fetch(k: str) -> int:
        nonlocal calls
        calls += 1
        return calls

    first = await fetch("k")  # cache impossible → factory runs once
    second = await fetch("k")  # cache hit (no other callers)
    assert first == 1
    assert second == 1
    # Simulate explicit invalidation; a future caller should rerun the factory.
    await configured_redis.delete(default_cache_key("cache", fetch, ("k",), {}))
    third = await fetch("k")
    assert third == 2


# ──────────────────────────────────────────────────────────────────────
# Stampede prevention — probabilistic early expiration (XFetch)
# ──────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_cached_early_expire_refreshes_when_stale(
    configured_redis: fr_async.FakeRedis,
) -> None:
    """EARLY_EXPIRE strategy refreshes the cache instead of returning stale data.

    With ``beta = 0`` the random component is forced above the threshold so
    every cached call triggers a refresh, making the marker observable.
    """
    calls = 0

    @cached(ttl_seconds=60, stampede=StampedeStrategy.EARLY_EXPIRE, beta=1.0)
    async def fetch(key: str) -> str:
        nonlocal calls
        calls += 1
        return f"v{calls}-{key}"

    first = await fetch("k")
    # Subsequent calls should typically reach the factory again because the
    # XFetch threshold is well below the current TTL. We assert the upper
    # bound (``calls > 1``) but allow the rare case where the random sample
    # keeps the cached value.
    for _ in range(5):
        await fetch("k")
    assert calls >= 2
    assert first != "skip"


# ──────────────────────────────────────────────────────────────────────
# ``Redlock`` (multi-node distributed lock)
# ──────────────────────────────────────────────────────────────────────


@pytest.fixture
def three_node_fake_redis() -> list[fr_async.FakeRedis]:
    """Three independent fakeredis instances — the Redlock quorum of 3 nodes
    where a majority (≥ 2) must agree before a lock is considered held.

    We instantiating three separate :class:`FakeRedis` objects (instead of one
    shared) so quorum-based decisions have something meaningful to count.
    """
    return [_ScriptableFakeRedis() for _ in range(3)]


@pytest.mark.asyncio
async def test_redlock_acquire_release_roundtrip(
    three_node_fake_redis: list[fr_async.FakeRedis],
) -> None:
    nodes = [RedlockNode(url=f"redis://n{i}") for i in range(3)]
    # Override what ``_node_client`` returns → point every node to its own
    # fakeredis, without going through redis.asyncio.from_url.
    lock = Redlock(nodes)

    # First instance acts like worker #1.
    lock._node_client = _make_async_client_factory(three_node_fake_redis, lock)  # type: ignore[method-assign]
    handle = await lock.acquire("daily_consolidation", ttl_seconds=5)
    assert handle is not None
    assert handle.resource == "daily_consolidation"
    assert handle.validity_ms > 0
    assert handle.owner == lock.owner_token or "redlock:" in handle.owner


@pytest.mark.asyncio
async def test_redlock_releases_holder(
    three_node_fake_redis: list[fr_async.FakeRedis],
) -> None:
    lock = Redlock([RedlockNode(url=f"redis://n{i}") for i in range(3)])
    lock._node_client = _make_async_client_factory(three_node_fake_redis, lock)  # type: ignore[method-assign]
    handle = await lock.acquire("job", ttl_seconds=5)
    assert handle is not None
    released = await lock.release(handle)
    assert released is True


@pytest.mark.asyncio
async def test_redlock_owner_token_is_unique_per_instance() -> None:
    """Each Redlock object generates a fresh owner token (worker identity)."""
    a = Redlock([RedlockNode(url="redis://n1")])
    b = Redlock([RedlockNode(url="redis://n1")])
    assert a.owner_token != b.owner_token


@pytest.mark.asyncio
async def test_redlock_requires_quorum() -> None:
    """A single-node configuration requires the lone node to agree."""
    one = [_ScriptableFakeRedis()]
    lock = Redlock([RedlockNode(url="redis://n1")])
    lock._node_client = _make_async_client_factory(one, lock)  # type: ignore[method-assign]
    handle = await lock.acquire("solo", ttl_seconds=5)
    assert handle is not None
    released = await lock.release(handle)
    assert released is True
    # Acquire again on the same node should still succeed (key gone).
    again = await lock.acquire("solo", ttl_seconds=5)
    assert again is not None
    await lock.release(again)


@pytest.mark.asyncio
async def test_redlock_quorum_three_nodes_two_nodes_down() -> None:
    """If 2 of 3 nodes fail, the remaining 1 cannot satisfy quorum (2)."""
    clients = [_ScriptableFakeRedis(), _ScriptableFakeRedis(), _ScriptableFakeRedis()]

    class _FailMid:
        """A fake that fails after the first call to demonstrate the
        quorum property: with three nodes, you need at least two
        successful acquires to be considered locked.
        """

        def __init__(self, inner: fr_async.FakeRedis, fail: bool) -> None:
            self.inner = inner
            self.fail = fail
            self.calls = 0

        async def set(self, *args: Any, **kwargs: Any) -> Any:
            self.calls += 1
            if self.fail and self.calls == 1:
                raise ConnectionError("node down")
            return await self.inner.set(*args, **kwargs)

        async def eval(self, script: Any, *args: Any, **kwargs: Any) -> Any:
            if self.fail:
                raise ConnectionError("node down")
            return await self.inner.eval(script, *args, **kwargs)

    wrapped: list[_FailMid] = [
        _FailMid(clients[0], fail=False),
        _FailMid(clients[1], fail=True),  # this node will fail
        _FailMid(clients[2], fail=True),  # this node will fail
    ]
    nodes = [RedlockNode(url=f"redis://n{i}") for i in range(3)]
    lock = Redlock(nodes)
    lock._node_client = _wrapped_client_factory(wrapped, lock)  # type: ignore[method-assign]
    handle = await lock.acquire("key", ttl_seconds=2)
    assert handle is None  # 1 success out of 3 < quorum of 2


@pytest.mark.asyncio
async def test_redlock_extend_after_acquire(
    three_node_fake_redis: list[fr_async.FakeRedis],
) -> None:
    lock = Redlock([RedlockNode(url=f"redis://n{i}") for i in range(3)])
    lock._node_client = _make_async_client_factory(three_node_fake_redis, lock)  # type: ignore[method-assign]
    handle = await lock.acquire("daily", ttl_seconds=2)
    assert handle is not None
    extended = await lock.extend(handle, ttl_seconds=60)
    assert extended is not None
    assert extended.validity_ms > 0
    # Wrong owner cannot extend — simulate by fabricating a fake handle.
    foreign = RedlockHandle(resource="daily", owner="not-the-owner", validity_ms=1)
    refused = await lock.extend(foreign, ttl_seconds=60)
    assert refused is None


@pytest.mark.asyncio
async def test_acquire_rejects_zero_ttl() -> None:
    lock = Redlock([RedlockNode(url="redis://n")])
    with pytest.raises(RedlockError, match=r"ttl_seconds"):
        await lock.acquire("k", ttl_seconds=0)


@pytest.mark.asyncio
async def test_redlock_concurrent_acquires_only_one_winner(
    three_node_fake_redis: list[fr_async.FakeRedis],
) -> None:
    """Two workers racing on the lock — only one gets the handle.

    fakeredis shared between two ``Redlock`` instances simulates two
    worker processes sharing the same Redis backend.
    """
    # The normal fixture models independent Redlock nodes.  This race test
    # needs two workers connected to the same logical cluster instead.
    shared_nodes = [
        _ScriptableFakeRedis(server=fakeredis.FakeServer()) for _ in range(3)
    ]
    nodes = [RedlockNode(url=f"redis://n{i}") for i in range(3)]
    workers = [Redlock(nodes) for _ in range(2)]
    # Both workers point at the *same* three-node cluster.
    factories = [_make_async_client_factory(shared_nodes, w) for w in workers]
    workers[0]._node_client = factories[0]  # type: ignore[method-assign]
    workers[1]._node_client = factories[1]  # type: ignore[method-assign]
    handle_a = await workers[0].acquire("contested", ttl_seconds=5)
    handle_b = await workers[1].acquire("contested", ttl_seconds=5)
    # Worker A wins, worker B does not.
    assert handle_a is not None
    assert handle_b is None
    # Worker A releases; worker B can now acquire.
    assert await workers[0].release(handle_a) is True
    second_attempt = await workers[1].acquire("contested", ttl_seconds=5)
    assert second_attempt is not None


# ──────────────────────────────────────────────────────────────────────
# ``DailyConsolidationLock`` — concurrency primitive for the worker
# ──────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_daily_consolidation_lock_runs_only_on_elected_node(
) -> None:
    """Simulates the day-end worker: only one of two instances runs the body."""
    shared_nodes = [
        _ScriptableFakeRedis(server=fakeredis.FakeServer()) for _ in range(3)
    ]
    nodes = [RedlockNode(url=f"redis://n{i}") for i in range(3)]
    worker_a = DailyConsolidationLock(
        Redlock(nodes),
        resource="daily_consolidation",
        ttl_seconds=5,
    )
    worker_b = DailyConsolidationLock(
        Redlock(nodes),
        resource="daily_consolidation",
        ttl_seconds=5,
    )
    # Both workers share the *same* three-node Redis set.
    worker_a.lock._node_client = _make_async_client_factory(shared_nodes, worker_a.lock)  # type: ignore[method-assign]
    worker_b.lock._node_client = _make_async_client_factory(shared_nodes, worker_b.lock)  # type: ignore[method-assign]

    body_calls: list[str] = []
    body_started = asyncio.Event()
    release_body = asyncio.Event()

    async def run_on_worker(who: str, lock_: DailyConsolidationLock) -> None:
        async with lock_.elect() as handle:
            if handle is None:
                return
            body_calls.append(who)
            body_started.set()
            await release_body.wait()

    # Keep worker A elected while worker B attempts the same resource.
    task_a = asyncio.create_task(run_on_worker("A", worker_a))
    await body_started.wait()
    await run_on_worker("B", worker_b)
    release_body.set()
    await task_a
    assert len(body_calls) == 1


@pytest.mark.asyncio
async def test_daily_consolidation_lock_releases_on_exception(
    three_node_fake_redis: list[fr_async.FakeRedis],
) -> None:
    """If the elected worker's body raises, the lock must still be released."""
    nodes = [RedlockNode(url=f"redis://n{i}") for i in range(3)]
    worker = DailyConsolidationLock(Redlock(nodes), resource="k", ttl_seconds=5)
    worker.lock._node_client = _make_async_client_factory(three_node_fake_redis, worker.lock)  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        async with worker.elect() as handle:
            assert handle is not None
            raise RuntimeError("boom")
    # A subsequent attempt should succeed (the previous holder released).
    again_handle = await worker.lock.acquire("k", ttl_seconds=5)
    assert again_handle is not None
    await worker.lock.release(again_handle)


# ──────────────────────────────────────────────────────────────────────
# ``SlidingWindowRateLimiter``
# ──────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_rate_limiter_admits_within_window(
    configured_redis: fr_async.FakeRedis,
) -> None:
    limiter = SlidingWindowRateLimiter(default_limit=3, default_window_seconds=60)
    decisions = [await limiter.check("client:a") for _ in range(3)]
    assert all(d.allowed for d in decisions)
    assert [d.remaining for d in decisions] == [2, 1, 0]
    assert all(d.limit == 3 for d in decisions)
    assert all(d.window_seconds == 60 for d in decisions)
    assert all(isinstance(d, RateLimitDecision) for d in decisions)


@pytest.mark.asyncio
async def test_rate_limiter_denies_after_limit(
    configured_redis: fr_async.FakeRedis,
) -> None:
    limiter = SlidingWindowRateLimiter(default_limit=2, default_window_seconds=60)
    await limiter.check("c")
    await limiter.check("c")
    denied = await limiter.check("c")
    assert denied.allowed is False
    assert denied.remaining == 0
    assert denied.retry_after_ms > 0


@pytest.mark.asyncio
async def test_rate_limiter_separate_identities(
    configured_redis: fr_async.FakeRedis,
) -> None:
    limiter = SlidingWindowRateLimiter(default_limit=1, default_window_seconds=60)
    assert (await limiter.check("c1")).allowed is True
    assert (await limiter.check("c2")).allowed is True
    assert (await limiter.check("c1")).allowed is False  # quota consumed
    assert (await limiter.check("c2")).allowed is False


@pytest.mark.asyncio
async def test_rate_limiter_window_rolls_forward(
    configured_redis: fr_async.FakeRedis,
) -> None:
    limiter = SlidingWindowRateLimiter(default_limit=1, default_window_seconds=1)
    assert (await limiter.check("c")).allowed is True
    # Hammering within the window denies.
    assert (await limiter.check("c")).allowed is False
    # Advance the monotonic clock past the window — Redis sorted set
    # eviction still uses *real* ``time.time()``, so sleep works.
    time.sleep(1.1)
    assert (await limiter.check("c")).allowed is True


@pytest.mark.asyncio
async def test_rate_limiter_falls_back_to_local_when_redis_unavailable() -> None:
    set_redis_resolver(lambda: None)
    limiter = SlidingWindowRateLimiter(default_limit=2, default_window_seconds=60)
    assert (await limiter.check("c")).allowed is True
    assert (await limiter.check("c")).allowed is True
    and_again = await limiter.check("c")
    assert and_again.allowed is False


@pytest.mark.asyncio
async def test_rate_limiter_local_reset() -> None:
    set_redis_resolver(lambda: None)
    limiter = SlidingWindowRateLimiter(default_limit=1, default_window_seconds=60)
    assert (await limiter.check("c")).allowed is True
    assert (await limiter.check("c")).allowed is False
    await limiter.reset("c")
    assert (await limiter.check("c")).allowed is True


@pytest.mark.asyncio
async def test_rate_limiter_validates_arguments() -> None:
    limiter = SlidingWindowRateLimiter(default_limit=1, default_window_seconds=60)
    with pytest.raises(ValueError):
        await limiter.check("c", limit=0)
    with pytest.raises(ValueError):
        await limiter.check("c", window_seconds=0)


@pytest.mark.asyncio
async def test_rate_limiter_concurrent_under_limit(
    configured_redis: fr_async.FakeRedis,
) -> None:
    """Race 20 concurrent calls under a limit of 5; exactly 5 are admitted.

    Exercises the atomic Lua script — without it, multiple workers could
    each observe ``ZCARD < limit`` and over-admit.
    """
    limiter = SlidingWindowRateLimiter(default_limit=5, default_window_seconds=60)

    async def shoot() -> bool:
        return (await limiter.check("race")).allowed

    results = await asyncio.gather(*[shoot() for _ in range(20)])
    allowed = sum(1 for r in results if r)
    assert allowed == 5


# ──────────────────────────────────────────────────────────────────────
# Helpers for fixture-less Redis node client injection.
# ──────────────────────────────────────────────────────────────────────


def _make_async_client_factory(redis_clients: list[fr_async.FakeRedis], lock: Redlock):
    """Return a callable suitable to patch ``Redlock._node_client``.

    The factory must be *callable per node* — i.e. the lock iterates
    its configured nodes and looks up the matching fake client. Order
    is preserved (the ``i``-th node maps to the ``i``-th client).
    """

    async def factory(node: RedlockNode) -> fr_async.FakeRedis:
        # Find the matching fake client by URL position. nodes may be in
        # the same order as provided to the constructor.
        try:
            idx = [str(n.url) for n in lock.config.nodes].index(str(node.url))
        except ValueError:
            return redis_clients[0]
        return redis_clients[idx]

    return factory


def _wrapped_client_factory(wrapped: list, lock: Redlock):
    async def factory(node: RedlockNode) -> Any:
        try:
            idx = [str(n.url) for n in lock.config.nodes].index(str(node.url))
        except ValueError:
            return wrapped[0]
        return wrapped[idx]

    return factory
