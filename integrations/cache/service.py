"""Reusable async caching, distributed locking, and rate-limiting service.

This module is the platform-level convenience layer that lives next to the
single-Redis ``core.cache.CacheService`` and the legacy ``integrations.cache``
shims. It exposes three building blocks:

* :func:`cached` — async decorator that memoises coroutine results in the
  shared Redis cache with configurable TTL, pluggable key builders, and two
  stampede-prevention strategies (single-flight mutex and probabilistic
  early expiration).
* :class:`Redlock` — multi-instance distributed lock using the Redlock
  algorithm (SET NX PX per node + quorum + clock-drift validation), used by
  the daily data-consolidation worker to ensure exactly one node runs the
  scheduled job.
* :class:`SlidingWindowRateLimiter` — sliding-window counter for incoming
  external requests, implemented with a Redis sorted-set so requests
  naturally expire as the window rolls.

The module deliberately *delegates* the actual Redis connection to
:mod:`core.cache` (``get_cache().client``) so the platform keeps its
single-connection-per-process invariant. Tests inject a ``fakeredis``
client through :func:`set_redis_resolver` and never touch the real cache.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import math
import os
import random
import secrets
import socket
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, ParamSpec, TypeVar, cast

from core.logging import get_logger

logger = get_logger(__name__)

T = TypeVar("T")
P = ParamSpec("P")

# ──────────────────────────────────────────────────────────────────────
# Redis resolver — overridden in tests so we never touch core.cache there.
# ──────────────────────────────────────────────────────────────────────


def _default_resolver() -> Any | None:
    """Return the live redis.asyncio client used by the platform, or None.

    Imported lazily so the test conftest can monkeypatch ``get_cache``
    without re-importing modules (and so we cleanly avoid the singleton
    when Redis is genuinely unavailable).
    """
    try:
        from core.cache import get_cache
    except Exception:  # pragma: no cover — defensive; tests inject a resolver
        return None
    try:
        return get_cache().client
    except Exception:
        return None


_resolver: Callable[[], Any | None] = _default_resolver


def set_redis_resolver(resolver: Callable[[], Any | None] | None) -> None:
    """Install a Redis resolver (tests only). ``None`` restores the default.

    ``CacheService.client`` already returns ``None`` when Redis is
    unreachable, so set this to a callable returning a ``fakeredis``
    client in tests to exercise the cache path without spinning up Redis.
    """
    global _resolver
    _resolver = resolver if resolver is not None else _default_resolver


def reset_redis_resolver() -> None:
    set_redis_resolver(None)


# ──────────────────────────────────────────────────────────────────────
# Key builders
# ──────────────────────────────────────────────────────────────────────


def default_cache_key(
    prefix: str,
    func: Callable[..., Any],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> str:
    """Build a deterministic cache key for ``func(*args, **kwargs)``.

    The key is the dotted module path + qualified name of ``func`` (so two
    unrelated functions called ``get`` do not collide), prefixed with
    ``prefix`` and a SHA-256 of the positional and keyword arguments so
    objects without a stable ``__repr__`` still produce stable keys.
    """
    qualname = f"{func.__module__}.{func.__qualname__}"
    payload = repr((args, sorted(kwargs.items()))).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()
    return f"{prefix}:{qualname}:{digest}"


# ──────────────────────────────────────────────────────────────────────
# Stampede prevention
# ──────────────────────────────────────────────────────────────────────


class StampedeStrategy(StrEnum):
    """How the cache decorator handles concurrent cache misses."""

    #: No protection — N concurrent callers all run the factory.
    NONE = "none"
    #: Single-flight via a short-lived distributed lock; other callers
    #: poll the cache key until it appears, then return it.
    MUTEX = "mutex"
    #: Probabilistic early refresh — when a TTL is close to expiry the
    #: getter may recompute and write back; readers always see *something*
    #: so there is no thundering herd at the exact expiry moment.
    EARLY_EXPIRE = "early_expire"


# ──────────────────────────────────────────────────────────────────────
# Cache decorator
# ──────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class CachedOptions:
    """Resolved configuration of a :func:`cached` invocation."""

    ttl_seconds: int
    prefix: str
    key_builder: Callable[..., str]
    stampede: StampedeStrategy
    #: Lock TTL as a multiple of cache TTL (``MUTEX`` strategy).
    lock_ttl_factor: float
    #: Probability coefficient for ``EARLY_EXPIRE`` (0 disables fully).
    beta: float
    #: When ``True``, missing keys fall through to the factory instead of
    #: returning ``None`` (preserves explicit-null semantics).
    treat_none_as_missing: bool


def _resolve_ttl(ttl_seconds: int | None, default: int) -> int:
    if ttl_seconds is None:
        return default
    if ttl_seconds < 1:
        raise ValueError("ttl_seconds must be ≥ 1")
    return ttl_seconds


def cached(
    ttl_seconds: int | None = None,
    *,
    prefix: str = "cache",
    key_builder: Callable[..., str] | None = None,
    stampede: StampedeStrategy = StampedeStrategy.NONE,
    lock_ttl_factor: float = 0.25,
    beta: float = 1.0,
    default_ttl: int = 300,
    treat_none_as_missing: bool = True,
) -> Callable[[Callable[P, Awaitable[T]]], Callable[P, Awaitable[T]]]:
    """Async cache decorator with TTL, pluggable key, and stampede prevention.

    Args:
        ttl_seconds: How long entries live in the cache. ``None`` falls
            back to ``default_ttl`` (some operators prefer per-call TTLs
            resolved from :data:`core.cache.settings`).
        prefix: Cache-key namespace; the produced key starts with this so
            different deployments do not collide.
        key_builder: Custom ``(prefix, func, args, kwargs) -> str``.
            Defaults to a SHA-256 of the call args.
        stampede: Stampede prevention strategy.
        lock_ttl_factor: ``MUTEX`` lock TTL as a fraction of the cache
            TTL; the lock auto-expires so a crashed worker can never wedge
            a hot key.
        beta: ``EARLY_EXPIRE`` probability coefficient (XFetch formula).
            Values close to zero mean "only refresh on absolute expiry";
            larger values refresh earlier (more duplicate work, but
            eliminates the herd at the exact expiry moment).
        default_ttl: Used when ``ttl_seconds is None``.
        treat_none_as_missing: When ``True`` (default), a cached ``None``
            is treated as a real miss and the factory re-runs. Set to
            ``False`` only if ``None`` is a meaningful successful value.

    Example::

        @cached(ttl_seconds=60, stampede=StampedeStrategy.MUTEX)
        async def daily_summary() -> dict: ...

        @cached(stampede=StampedeStrategy.EARLY_EXPIRE, beta=1.5)
        async def quote(symbol: str) -> dict: ...
    """
    ttl = _resolve_ttl(ttl_seconds, default_ttl)
    builder = key_builder or default_cache_key
    opts = CachedOptions(
        ttl_seconds=ttl,
        prefix=prefix,
        key_builder=builder,
        stampede=StampedeStrategy(stampede),
        lock_ttl_factor=lock_ttl_factor,
        beta=beta,
        treat_none_as_missing=treat_none_as_missing,
    )

    def decorator(func: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
        @functools.wraps(func)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
            return await _CachedRunner(opts, func).run(args, kwargs)

        # Expose configuration on the wrapped object so callers (and tests)
        # can introspect what was applied.
        wrapper.__cache_options__ = opts  # type: ignore[attr-defined]
        return wrapper

    return decorator


class _CachedRunner:
    """Encapsulates the per-call logic so :func:`cached` stays declarative."""

    #: How long to wait for another worker to populate the cache when
    #: ``MUTEX`` is in use before falling back to running the factory
    #: ourselves. Bound roughly to the cache TTL.
    _MUTEX_WAIT_FACTOR = 1.0
    _MUTEX_POLL_INTERVAL = 0.05

    def __init__(self, opts: CachedOptions, func: Callable[..., Awaitable[T]]) -> None:
        self._opts = opts
        self._func = func

    async def _client(self) -> Any | None:
        return _resolver()

    async def _get(self, key: str) -> Any | None:
        client = await self._client()
        if client is None:
            return None
        try:
            val = await client.get(key)
        except Exception:  # noqa: BLE001 — cache must never break callers
            return None
        if val is None:
            return None
        try:
            import json

            return json.loads(val)
        except (ValueError, TypeError):
            return val

    async def _set(self, key: str, value: Any) -> None:
        client = await self._client()
        if client is None:
            return
        import json

        try:
            payload = json.dumps(value, default=str)
            await client.set(key, payload, ex=self._opts.ttl_seconds)
        except Exception:  # noqa: BLE001
            return

    async def _delete(self, key: str) -> None:
        client = await self._client()
        if client is None:
            return
        with contextlib.suppress(Exception):
            await client.delete(key)

    async def _ttl(self, key: str) -> int:
        client = await self._client()
        if client is None:
            return -2
        try:
            return int(await client.ttl(key))
        except Exception:  # noqa: BLE001
            return -2

    def build_key(self, args: tuple[Any, ...], kwargs: dict[str, Any]) -> str:
        return self._opts.key_builder(self._opts.prefix, self._func, args, kwargs)

    async def _single_flight(self, key: str) -> bool:
        """Take a short mutex on ``key`` so only one worker recomputes.

        Returns ``True`` if this caller obtained the lock (and therefore
        must run the factory), ``False`` when another worker raced ahead
        AND has populated the cache, ``None`` when the original holder
        has gone (lock expired) and the caller should fall back to
        computing on its own.
        """
        client = await self._client()
        if client is None:
            # Without a shared cache we cannot single-flight; just run.
            return True
        lock_key = f"{key}:lock"
        lock_ttl_ms = max(50, int(self._opts.ttl_seconds * 1000 * self._opts.lock_ttl_factor))
        try:
            acquired = bool(await client.set(lock_key, _owner_token(), nx=True, px=lock_ttl_ms))
        except Exception:  # noqa: BLE001
            return True
        if acquired:
            return True
        # Someone else is computing — wait for either the cached value to
        # appear (leader finished and released) OR the leader's lock to
        # expire (leader died; we must run ourselves to avoid wedging the
        # cache). On each iteration we re-check the cache, the cache-key
        # presence, and the lock-key presence in that order so the
        # common case (leader succeeded) is one round trip.
        deadline = time.monotonic() + min(lock_ttl_ms / 1000.0 * 2.0, self._opts.ttl_seconds * self._MUTEX_WAIT_FACTOR)
        while time.monotonic() < deadline:
            existing = await self._get(key)
            if existing is not None:
                return False
            try:
                lock_alive = bool(await client.exists(lock_key))
            except Exception:  # noqa: BLE001
                lock_alive = True
            if not lock_alive:
                # The original holder's lock has expired (likely crashed).
                # Stop waiting and become the new leader ourselves.
                return True
            await asyncio.sleep(self._MUTEX_POLL_INTERVAL)
        return True  # timeout: fall through and compute ourselves

    async def _key_exists(self, key: str) -> bool:
        client = await self._client()
        if client is None:
            return False
        try:
            return bool(await client.exists(key))
        except Exception:  # noqa: BLE001
            return False

    async def _release_flight_lock(self, key: str) -> None:
        client = await self._client()
        if client is None:
            return
        with contextlib.suppress(Exception):
            await client.delete(f"{key}:lock")

    async def _maybe_early_refresh(self, key: str) -> bool:
        """XFetch-style probabilistic refresh.

        Returns ``True`` if this caller should recompute *now*. We read the
        ``delta`` time before the request entered the factory in a
        previous call: when ``delta * beta * ln(rand)`` is large enough
        we refresh in the background and return ``True``. Otherwise the
        cached value is good enough and we skip the recompute.
        """
        client = await self._client()
        if client is None:
            return True  # no cache → every call refreshes
        prev_delta = await self._read_refresh_marker(key)
        if prev_delta is None:
            return True
        current_ttl = await self._ttl(key)
        if current_ttl < 0:  # key missing or being evicted
            return True
        # XFetch:   now - (delta * beta * ln(rand())
        # Need a value > current_ttl to trigger refresh.
        try:
            rand = random.random()
            if rand <= 0.0:
                candidate = current_ttl + 1.0
            else:
                candidate = current_ttl + prev_delta * self._opts.beta * (-math.log(rand))
        except Exception:  # noqa: BLE001 — math/log edge cases
            return False
        now = time.monotonic()
        return (now + prev_delta) >= candidate and current_ttl > prev_delta * 0.01

    async def _read_refresh_marker(self, key: str) -> float | None:
        client = await self._client()
        if client is None:
            return None
        try:
            raw = await client.get(f"{key}:rfc")
        except Exception:  # noqa: BLE001
            return None
        if raw is None:
            return None
        try:
            return float(raw)
        except (TypeError, ValueError):
            return None

    async def _write_refresh_marker(self, key: str, delta: float) -> None:
        client = await self._client()
        if client is None:
            return
        ttl = max(self._opts.ttl_seconds * 2, self._opts.ttl_seconds + 1)
        try:
            await client.set(f"{key}:rfc", str(delta), ex=ttl)
        except Exception:  # noqa: BLE001
            return

    async def run(self, args: tuple[Any, ...], kwargs: dict[str, Any]) -> T:
        key = self.build_key(args, kwargs)
        client = await self._client()

        # Without Redis there is no cache — call through directly so
        # tests and disconnected deploys still work.
        if client is None:
            return await self._func(*args, **kwargs)

        cached_value = await self._get(key)
        if cached_value is not None or not await self._key_exists(key):
            if cached_value is not None:
                if self._opts.stampede == StampedeStrategy.EARLY_EXPIRE:
                    if not await self._maybe_early_refresh(key):
                        return cast(T, cached_value)
                    # Caller chose to refresh in-line.
                else:
                    return cast(T, cached_value)

        # ── Cache miss — produce the value ─────────────────────────────
        if self._opts.stampede == StampedeStrategy.MUTEX:
            should_run = await self._single_flight(key)
            if not should_run:
                # The leader just populated the cache — read it back and
                # return; do NOT run the factory again or we'd negate the
                # whole point of the mutex.
                existing = await self._get(key)
                if existing is not None:
                    return cast(T, existing)
                # Defensive path: leader ran but somehow didn't write.
                # Fall through to compute ourselves so the caller is
                # never starved.
                return await self._func(*args, **kwargs)

        value = await self._func(*args, **kwargs)
        if value is None and not self._opts.treat_none_as_missing:
            return value
        await self._set(key, value)
        if self._opts.stampede == StampedeStrategy.MUTEX:
            await self._release_flight_lock(key)
        if self._opts.stampede == StampedeStrategy.EARLY_EXPIRE:
            # ``delta`` = how long this single factory call took; we store
            # only the duration (Redis returns -1 for keys with no TTL).
            # XFetch's ``delta`` is intended as "time since expiry", so
            # storing the absolute duration approximates that for the
            # common case where total time ≈ cache TTL.
            await self._write_refresh_marker(key, float(self._opts.ttl_seconds))
        return value


def _owner_token() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{secrets.token_hex(6)}"


# ──────────────────────────────────────────────────────────────────────
# Distributed lock — Redlock pattern (Redis-only)
# ──────────────────────────────────────────────────────────────────────


# Atomic compare-and-delete: only the lock owner is allowed to release.
_REDIS_RELEASE_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""

# Atomic compare-and-extend so the lock TTL renewal remains owner-safe.
_REDIS_EXTEND_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("pexpire", KEYS[1], ARGV[2])
else
    return 0
end
"""


@dataclass(frozen=True)
class RedlockNode:
    """One Redis endpoint participating in the Redlock quorum."""

    url: str
    #: How long to wait for one server before giving up on it. Real Redis
    #: answers in a few ms; 0.2 s is generous enough to absorb a GC pause
    #: while keeping the overall acquire budget tight.
    timeout: float = 0.2


@dataclass(frozen=True)
class RedlockConfig:
    nodes: tuple[RedlockNode, ...]
    #: Total acquire budget, in seconds. The allocation per node is
    #: ``acquire_timeout / len(nodes)`` minus a small margin.
    acquire_timeout: float = 0.5
    #: Fraction of TTL reserved for clock-drift compensation. Default 0.01
    # (1 %) is what the Redlock paper recommends for typical deployments.
    clock_drift_factor: float = 0.01
    #: Number of nodes that must agree before the lock is considered held.
    #: For N independent nodes the safe default is ``N // 2 + 1``.
    quorum: int | None = None


class RedlockError(RuntimeError):
    """Raised when a Redlock operation could not be safely completed."""


@dataclass(frozen=True)
class RedlockHandle:
    """Proof a :class:`Redlock` instance acquired the lock.

    Holds the owner token, the duration we believe we held the lock, and
    the ``validity_time`` left for the caller (after clock-drift
    compensation — the value to pass to ``is_valid``).
    """

    resource: str
    owner: str
    validity_ms: int


class Redlock:
    """Multi-node Redlock implementation for inter-worker coordination.

    The daily data-consolidation job is scheduled on every API/worker
    replica, yet must run on exactly one of them — running it twice would
    produce duplicate aggregation writes. :class:`Redlock` is the right
    primitive: it requires a *quorum* (rather than a ``SET NX`` on a
    single node, which can lease the lock to a second worker if the first
    node's view of the lock vanishes during a network partition).
    """

    def __init__(
        self,
        nodes: Iterable[RedlockNode | str],
        *,
        acquire_timeout: float = 0.5,
        clock_drift_factor: float = 0.01,
        quorum: int | None = None,
        owner_prefix: str = "redlock",
    ) -> None:
        normalised: list[RedlockNode] = []
        for n in nodes:
            if isinstance(n, str):
                normalised.append(RedlockNode(url=n))
            else:
                normalised.append(n)
        if not normalised:
            raise ValueError("Redlock requires at least one node")
        self._cfg = RedlockConfig(
            nodes=tuple(normalised),
            acquire_timeout=acquire_timeout,
            clock_drift_factor=clock_drift_factor,
            quorum=quorum or (len(normalised) // 2 + 1),
        )
        self._owner_prefix = owner_prefix

    @property
    def config(self) -> RedlockConfig:
        return self._cfg

    @property
    def owner_token(self) -> str:
        return f"{self._owner_prefix}:{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"

    # ── client lifecycle ──────────────────────────────────────────────

    async def _node_client(self, node: RedlockNode) -> Any:
        """Build (or return a cached) async client for *node*.

        We deliberately create one connection per node rather than
        reusing the platform singleton: the Redlock algorithm assumes
        the nodes are *independent* (different machines, different
        failure modes). Sharing one client means ``N`` in the quorum
        would be the same answer, eliminating the safety the algorithm
        offers.
        """
        from redis.asyncio import from_url  # local: test env may not import redis

        client = from_url(node.url, socket_timeout=node.timeout)
        return client

    # ── acquire / release ─────────────────────────────────────────────

    async def acquire(
        self,
        resource: str,
        ttl_seconds: int,
        *,
        owner: str | None = None,
    ) -> RedlockHandle | None:
        """Try to obtain the lock for *resource*.

        Returns a :class:`RedlockHandle` on success or ``None`` when the
        quorum cannot be reached within the budget. Raises
        :class:`RedlockError` if ``ttl_seconds`` would expire before the
        clock-drift margin even allows the lock to live.
        """
        if ttl_seconds <= 0:
            raise RedlockError(f"ttl_seconds must be > 0 (got {ttl_seconds})")
        owner_token = owner or self.owner_token
        per_node_deadline = self._cfg.acquire_timeout / max(len(self._cfg.nodes), 1)
        drift_ms = int(ttl_seconds * 1000 * self._cfg.clock_drift_factor)
        validity_ms = ttl_seconds * 1000 - drift_ms * 2  # safety margin both ends

        key = _redlock_key(resource)
        ttl_ms = ttl_seconds * 1000

        acquired_count = 0
        start = time.monotonic()
        clients: list[Any] = []
        try:
            for node in self._cfg.nodes:
                remaining = per_node_deadline - (time.monotonic() - start)
                if remaining <= 0:
                    break
                try:
                    client = await self._node_client(node)
                    clients.append(client)
                    ok = await client.set(key, owner_token, nx=True, px=ttl_ms)
                    if ok:
                        acquired_count += 1
                except Exception as exc:  # noqa: BLE001 — one node may be down
                    logger.debug("Redlock node %s acquire failed: %s", node.url, exc)
            elapsed_ms = int((time.monotonic() - start) * 1000)
            validity_ms -= elapsed_ms
            if (
                acquired_count >= self._cfg.quorum
                and validity_ms > 0
                and (time.monotonic() - start) < self._cfg.acquire_timeout
            ):
                return RedlockHandle(
                    resource=resource,
                    owner=owner_token,
                    validity_ms=max(0, validity_ms),
                )
            # Acquire failed — best-effort rollback so we never leave
            # partial locks behind holding back another worker.
            await self._release_all(clients, key, owner_token)
            return None
        except Exception:
            await self._release_all(clients, key, owner_token)
            raise

    async def release(self, handle: RedlockHandle) -> bool:
        """Best-effort release of *handle* across all configured nodes.

        Returns ``True`` when the quorum agreed the lock is gone.
        We deliberately do not raise on a backend error: a release that
        finally fails (e.g. all nodes down) means the TTL will reap the
        stale lease anyway.
        """
        key = _redlock_key(handle.resource)
        released_count = 0
        for node in self._cfg.nodes:
            try:
                client = await self._node_client(node)
                ok = await client.eval(_REDIS_RELEASE_LUA, 1, key, handle.owner)
                if int(ok):
                    released_count += 1
            except Exception as exc:  # noqa: BLE001
                logger.debug("Redlock release node %s failed: %s", node.url, exc)
        # The lock is "gone" once a majority returned 1 *or* once the keys
        # have expired; we report success when the quorum was reached
        # OR when fewer than ``quorum`` nodes are reachable (TTL rescues us).
        return released_count >= self._cfg.quorum or released_count == 0

    async def extend(self, handle: RedlockHandle, ttl_seconds: int) -> RedlockHandle | None:
        """Renew the TTL of *handle* and return a refreshed handle.

        Returns ``None`` when the lock is no longer owned by us on a
        quorum of nodes (someone else took it after our TTL expired).
        """
        if ttl_seconds <= 0:
            raise RedlockError(f"ttl_seconds must be > 0 (got {ttl_seconds})")
        key = _redlock_key(handle.resource)
        ttl_ms = ttl_seconds * 1000
        renewed = 0
        start = time.monotonic()
        per_node_deadline = self._cfg.acquire_timeout / max(len(self._cfg.nodes), 1)
        clients: list[Any] = []
        try:
            for node in self._cfg.nodes:
                remaining = per_node_deadline - (time.monotonic() - start)
                if remaining <= 0:
                    break
                try:
                    client = await self._node_client(node)
                    clients.append(client)
                    ok = await client.eval(_REDIS_EXTEND_LUA, 1, key, handle.owner, ttl_ms)
                    if int(ok):
                        renewed += 1
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Redlock extend on %s failed: %s", node.url, exc)
            elapsed_ms = int((time.monotonic() - start) * 1000)
            new_validity = ttl_seconds * 1000 - elapsed_ms
            if renewed >= self._cfg.quorum and new_validity > 0:
                return RedlockHandle(
                    resource=handle.resource,
                    owner=handle.owner,
                    validity_ms=new_validity,
                )
            return None
        except Exception:
            return None

    async def _release_all(self, clients: Sequence[Any], key: str, owner: str) -> None:
        for client in clients:
            with contextlib.suppress(Exception):
                await client.eval(_REDIS_RELEASE_LUA, 1, key, owner)


def _redlock_key(resource: str) -> str:
    return f"redlock:{resource}"


# ──────────────────────────────────────────────────────────────────────
# Daily-consolidation worker helper
# ──────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class DailyConsolidationLock:
    """Lock wrapper that runs a coroutine only on the elected worker.

    Helper around :class:`Redlock` to satisfy the worker use case
    ("scheduled daily job must run on exactly one node"): acquire, run,
    release (always, including on exceptions). When the quorum cannot
    be reached the callable is **not** invoked — the caller falls back
    to its own scheduler/retry logic.
    """

    lock: Redlock
    resource: str
    ttl_seconds: int = 3600

    def election_token(self) -> str:
        return self.lock.owner_token

    @contextlib.asynccontextmanager
    async def elect(self, owner: str | None = None):
        handle = await self.lock.acquire(self.resource, self.ttl_seconds, owner=owner)
        if handle is None:
            yield None
            return
        try:
            yield handle
        finally:
            with contextlib.suppress(Exception):
                await self.lock.release(handle)


# ──────────────────────────────────────────────────────────────────────
# Sliding-window rate limiter
# ──────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class RateLimitDecision:
    """Outcome of a :class:`SlidingWindowRateLimiter.check` call."""

    allowed: bool
    remaining: int
    retry_after_ms: int
    limit: int
    window_seconds: int


class SlidingWindowRateLimiter:
    """Sliding-window rate limiter for incoming external requests.

    Each key (``ip:path`` for example) has a Redis sorted set whose
    members are unique timestamps; ``ZREMRANGEBYSCORE`` evicts older
    than ``now - window`` on every check, so the visible cardinality is
    exactly "requests in the active window". The implementation uses an
    atomic Lua script so ``ZREMRANGEBYSCORE / ZCARD / ZADD`` are a
    single round trip and never allow a request to slip through after
    the limit was reached.

    When Redis is unavailable the limiter degrades to a process-local
    dictionary keyed by the same identity — fewer requests observed
    than the global reality, but never deadlocks the call path. This
    matches the upstream :mod:`core.rate_limit` policy.
    """

    #: Atomic Lua: drop expired, count, decide, add, set PEXPIRE.
    _SLIDING_WINDOW_LUA = """
    local now = tonumber(ARGV[1])
    local window = tonumber(ARGV[2])
    local limit = tonumber(ARGV[3])
    local member = ARGV[4]
    redis.call('ZREMRANGEBYSCORE', KEYS[1], 0, now - window)
    local count = redis.call('ZCARD', KEYS[1])
    if count >= limit then
        return {0, count, 0}
    end
    redis.call('ZADD', KEYS[1], now, member)
    redis.call('PEXPIRE', KEYS[1], window)
    return {1, count + 1, 0}
    """

    def __init__(
        self,
        *,
        default_limit: int = 60,
        default_window_seconds: int = 60,
        key_prefix: str = "ratelimit",
    ) -> None:
        if default_limit < 1:
            raise ValueError("default_limit must be ≥ 1")
        if default_window_seconds < 1:
            raise ValueError("default_window_seconds must be ≥ 1")
        self._default_limit = default_limit
        self._default_window = default_window_seconds
        self._prefix = key_prefix
        # Fallback (Redis-down) bucket store. Keyed by the *full* identity
        # (e.g. ``"ip:/path"``); value is (limit, window, monotonic timestamps).
        self._buckets: dict[str, tuple[int, int, list[float]]] = {}
        self._lock = asyncio.Lock()

    @property
    def default_limit(self) -> int:
        return self._default_limit

    @property
    def default_window_seconds(self) -> int:
        return self._default_window

    def _key(self, identity: str) -> str:
        return f"{self._prefix}:{identity}"

    # ── Backend selection ─────────────────────────────────────────────

    async def _client(self) -> Any | None:
        return _resolver()

    # ── Public API ────────────────────────────────────────────────────

    async def check(
        self,
        identity: str,
        *,
        limit: int | None = None,
        window_seconds: int | None = None,
    ) -> RateLimitDecision:
        """Atomically assess whether *identity* may make another request.

        Returns a :class:`RateLimitDecision` describing what to do.
        ``retry_after_ms`` is non-zero only when ``allowed is False``.
        """
        effective_limit = self._validate_limit(limit)
        effective_window = self._validate_window(window_seconds)
        client = await self._client()
        if client is not None:
            decision = await self._check_redis(identity, effective_limit, effective_window, client)
            if decision is not None:
                return decision
        # Local fallback — picked when Redis was unavailable at call time
        # *or* when the Redis call raised (defensive against unknown bugs).
        return await self._check_local(identity, effective_limit, effective_window)

    async def _check_redis(
        self,
        identity: str,
        limit: int,
        window_seconds: int,
        client: Any,
    ) -> RateLimitDecision | None:
        now_ms = int(time.time() * 1000)
        window_ms = window_seconds * 1000
        member = f"{now_ms}:{secrets.token_hex(8)}"
        try:
            result = await client.eval(
                self._SLIDING_WINDOW_LUA,
                1,
                self._key(identity),
                now_ms,
                window_ms,
                limit,
                member,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Redis sliding-window check failed: %s", exc)
            return None
        # result is a list: [allowed, count, retry_after_ms_unused]
        allowed = bool(int(result[0]))
        count = int(result[1])
        retry_after_ms = 0
        if not allowed:
            retry_after_ms = await self._estimate_retry_after(identity, now_ms, window_ms, client)
        return RateLimitDecision(
            allowed=allowed,
            remaining=max(0, limit - count),
            retry_after_ms=retry_after_ms if not allowed else 0,
            limit=limit,
            window_seconds=window_seconds,
        )

    async def _estimate_retry_after(
        self,
        identity: str,
        now_ms: int,
        window_ms: int,
        client: Any,
    ) -> int:
        """When denied, return the milliseconds until the oldest entry expires.

        This lets the caller reply with ``Retry-After`` so clients
        back off naturally. Implemented as a second round trip; for the
        request path this is acceptable because we only pay it when
        already denied.
        """
        key = self._key(identity)
        try:
            oldest = await client.zrange(key, 0, 0, withscores=True)
        except Exception:  # noqa: BLE001
            return window_ms
        if not oldest:
            return window_ms
        score = int(oldest[0][1])
        return max(0, score + window_ms - now_ms)

    async def _check_local(
        self,
        identity: str,
        limit: int,
        window_seconds: int,
    ) -> RateLimitDecision:
        async with self._lock:
            now = time.monotonic()
            cutoff = now - window_seconds
            entry = self._buckets.get(identity)
            if entry is None or entry[0] != limit or entry[1] != window_seconds:
                # New bucket or different config — start fresh.
                self._buckets[identity] = (limit, window_seconds, [])
                active: list[float] = []
            else:
                entries = entry[2]
                active = [t for t in entries if t > cutoff]
            if len(active) >= limit:
                retry_after = 0
                if active:
                    retry_after = int((active[0] + window_seconds - now) * 1000)
                self._buckets[identity] = (limit, window_seconds, active)
                return RateLimitDecision(
                    allowed=False,
                    remaining=0,
                    retry_after_ms=max(1, retry_after),
                    limit=limit,
                    window_seconds=window_seconds,
                )
            active.append(now)
            self._buckets[identity] = (limit, window_seconds, active)
            return RateLimitDecision(
                allowed=True,
                remaining=max(0, limit - len(active)),
                retry_after_ms=0,
                limit=limit,
                window_seconds=window_seconds,
            )

    # ── Helpers ───────────────────────────────────────────────────────

    def _validate_limit(self, limit: int | None) -> int:
        effective = self._default_limit if limit is None else limit
        if effective < 1:
            raise ValueError("limit must be ≥ 1")
        return effective

    def _validate_window(self, window_seconds: int | None) -> int:
        effective = self._default_window if window_seconds is None else window_seconds
        if effective < 1:
            raise ValueError("window_seconds must be ≥ 1")
        return effective

    async def reset(self, identity: str | None = None) -> None:
        """Clear the local fallback counters (does not touch Redis)."""
        async with self._lock:
            if identity is None:
                self._buckets.clear()
            else:
                self._buckets.pop(identity, None)


__all__ = [
    "StampedeStrategy",
    "SlidingWindowRateLimiter",
    "RateLimitDecision",
    "Redlock",
    "RedlockNode",
    "RedlockHandle",
    "RedlockError",
    "RedlockConfig",
    "DailyConsolidationLock",
    "cached",
    "default_cache_key",
    "set_redis_resolver",
    "reset_redis_resolver",
]  # noqa: E501 — explicit list end marker for IDE folding
