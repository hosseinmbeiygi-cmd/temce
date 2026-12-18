"""Per-provider rate limiter (token bucket) for background workers.

External data providers (TSETMC, BrsApi.ir, Codal, FRED, …) actively throttle
or ban callers that exceed their quota. The scheduler pumps jobs every two
minutes and the worker pulls several of them concurrently, so a single busy
day can burn the entire quota in a few oversubscribed windows.

This module gives every worker the same primitive the teams behind those
providers recommend: a per-key *token bucket* with refill-on-read. Callers
``await acquire("tsetmc")`` before hitting the upstream; the call resolves
once a token is available, or returns immediately when configured in
non-blocking mode (the caller decides whether to drop or re-enqueue).

The bucket is shared across worker processes through Redis (atomic Lua so a
multi-replica deployment cannot double-issue tokens). When Redis is
unreachable the limiter falls back to a per-process bucket so a single
worker still protects itself from runaway loops in dev/test.

Typical usage::

    limiter = ProviderRateLimiter()
    if not await limiter.acquire("tsetmc", blocking=False):
        raise RateLimitedError("tsetmc")
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from core.cache import get_cache
from core.logging import get_logger

logger = get_logger(__name__)


# ── Exceptions ───────────────────────────────────────────────


class RateLimitedError(RuntimeError):
    """Raised when a non-blocking acquire could not consume a token."""


# ── Lua: atomic consume with refill ──────────────────────────
# The bucket holds `capacity` tokens and refills at `refill_per_ms`. We
# fetch/create the current state, refill based on elapsed wall-clock, then
# consume one token if any remain — all in one round-trip so concurrent
# workers can never both "consume the last token at the same instant".
#
# Keys: bucket hash.  Args: capacity, refill_per_ms, now_ms, cost (always 1


_CONSUME_LUA = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local refill_per_ms = tonumber(ARGV[2])
local now_ms = tonumber(ARGV[3])
local cost = tonumber(ARGV[4])

local data = redis.call("HMGET", key, "tokens", "updated_ms")
local tokens = tonumber(data[1])
local updated_ms = tonumber(data[2])
if tokens == nil then
    tokens = capacity
    updated_ms = now_ms
end

local elapsed = math.max(0, now_ms - updated_ms)
tokens = math.min(capacity, tokens + elapsed * refill_per_ms)

local allowed = 0
if tokens >= cost then
    tokens = tokens - cost
    allowed = 1
end

redis.call("HMSET", key, "tokens", tokens, "updated_ms", now_ms)
redis.call("PEXPIRE", key, math.max(60000, math.ceil(capacity / refill_per_ms) * 2))
return {allowed, tokens}
"""


# ── Bucket spec ──────────────────────────────────────────────


@dataclass(frozen=True)
class BucketSpec:
    """Static configuration for one provider key.

    ``capacity`` is the burst budget (max tokens the bucket can hold);
    ``refill_per_second`` is the long-run rate the worker can sustain.
    Defaults to one call per second with a 5-call burst — enough for
    periodic jobs while still blocking runaway loops.
    """

    capacity: int = 5
    refill_per_second: float = 1.0

    @property
    def refill_per_ms(self) -> float:
        return self.refill_per_second / 1000.0


# ── ProviderRateLimiter ──────────────────────────────────────


class ProviderRateLimiter:
    """Per-provider token bucket shared across worker processes.

    Each ``key`` (typically the provider hostname or job_type) gets its own
    bucket. The default spec applies when the caller doesn't pass one; pass
    a custom :class:`BucketSpec` to ``acquire`` to register a new provider
    on the fly.

    The class is safe to construct once at startup and call from any
    coroutine. When Redis is unreachable the in-process fallback still
    protects the single worker from itself.
    """

    DEFAULT_KEY = "__default__"
    REDIS_PREFIX = "rl:provider:"

    def __init__(
        self,
        client: Any | None = None,
        clock: Callable[[], float] | None = None,
        default_spec: BucketSpec | None = None,
    ) -> None:
        self._client = client
        self._clock = clock or time.monotonic
        self._default_spec = default_spec or BucketSpec()
        # Per-key explicit overrides chosen at the call site.
        self._specs: dict[str, BucketSpec] = {}
        # In-memory fallback state (key → (tokens, updated_monotonic)).
        self._buckets: dict[str, tuple[float, float]] = {}
        self._mem_lock = asyncio.Lock()

    # ── Registration ──────────────────────────────────────

    def configure(self, key: str, spec: BucketSpec) -> None:
        """Override the bucket size/refill for *key* (e.g. throttling TSETMC)."""
        self._specs[key] = spec

    # ── Redis plumbing ─────────────────────────────────────

    def _redis(self) -> Any | None:
        if self._client is not None:
            return self._client
        try:
            return get_cache().client
        except Exception:  # noqa: BLE001 — limiter must never crash the worker
            return None

    def _spec_for(self, key: str) -> BucketSpec:
        return self._specs.get(key, self._default_spec)

    async def _consume(self, key: str, spec: BucketSpec) -> tuple[bool, float]:
        """Consume one token; returns ``(allowed, tokens_remaining)``."""
        client = self._redis()
        if client is not None:
            try:
                now_ms = int(time.time() * 1000)
                result = await client.eval(
                    _CONSUME_LUA,
                    1,
                    f"{self.REDIS_PREFIX}{key}",
                    spec.capacity,
                    spec.refill_per_ms,
                    now_ms,
                    1,
                )
                # ``redis.asyncio`` decodes to int/float consistently.
                allowed = bool(int(result[0]))
                remaining = float(result[1])
                return allowed, remaining
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "RateLimiter redis call failed for %s; falling back to in-memory: %s",
                    key,
                    exc,
                )
        # In-memory fallback (single-worker protection only).
        return await self._consume_memory(key, spec)

    async def _consume_memory(self, key: str, spec: BucketSpec) -> tuple[bool, float]:
        async with self._mem_lock:
            now = self._clock()
            tokens, updated = self._buckets.get(key, (float(spec.capacity), now))
            elapsed = max(0.0, now - updated)
            tokens = min(float(spec.capacity), tokens + elapsed * spec.refill_per_second)
            if tokens >= 1.0:
                tokens -= 1.0
                allowed = True
            else:
                allowed = False
            self._buckets[key] = (tokens, now)
            return allowed, tokens

    # ── Public API ────────────────────────────────────────

    async def acquire(
        self,
        key: str = DEFAULT_KEY,
        *,
        spec: BucketSpec | None = None,
        blocking: bool = False,
        max_wait_seconds: float = 5.0,
    ) -> bool:
        """Try to consume one token for *key*.

        Returns ``True`` when a token was consumed and the caller may
        proceed. With ``blocking=True`` the call awaits until a token is
        available or ``max_wait_seconds`` elapses; with ``blocking=False``
        it returns ``False`` immediately when the bucket is empty
        (callers typically requeue or skip the job).
        """
        chosen = spec or self._spec_for(key)
        if not blocking:
            allowed, _remaining = await self._consume(key, chosen)
            return allowed

        # Deadline uses wall-clock monotonic — not the injected ``clock`` —
        # so test-time ``asyncio.sleep`` advances the deadline naturally
        # without the test having to wire a synthetic clock forward.
        deadline = time.monotonic() + max(0.0, max_wait_seconds)
        poll_interval = max(0.01, min(0.5, 1.0 / max(chosen.refill_per_second, 0.1)))
        while True:
            allowed, _remaining = await self._consume(key, chosen)
            if allowed:
                return True
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(poll_interval)

    def require(
        self,
        key: str = DEFAULT_KEY,
        *,
        spec: BucketSpec | None = None,
        blocking: bool = False,
        max_wait_seconds: float = 5.0,
    ) -> Callable[[], Awaitable[bool]]:
        """Decorator-style wrapper that gates the wrapped coroutine.

        Usage::

            @limiter.require("tsetmc")
            async def fetch_quote(symbol: str) -> Quote: ...
        """
        outer_key, outer_spec = key, spec

        async def _gate() -> bool:
            return await self.acquire(
                outer_key,
                spec=outer_spec,
                blocking=blocking,
                max_wait_seconds=max_wait_seconds,
            )

        return _gate


__all__ = ["BucketSpec", "ProviderRateLimiter", "RateLimitedError"]
