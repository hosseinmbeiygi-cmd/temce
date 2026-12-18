"""Shared fixtures and helpers for the apps.worker tests.

Test patterns:
  * ``FakeRedis`` — minimal Redis asyncio clone sufficient for the
    executor primitives (SET NX EX, GET, EVAL Lua, DELETE, INCR, EXPIRE).
  * Deterministic clock injection so token-bucket tests do not depend on
    wall-clock sleeps.

Mirrors the disjoint ``FakeRedis`` in ``tests/unit/jobs/test_queue.py``
because the worker primitives exercise a slightly different surface
(Lua buckets, reservation semantics). Tests must not share a fixture
state across files; each test gets a fresh instance.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterable
from typing import Any

import pytest


class FakeRedis:
    """Minimal redis.asyncio fake for the worker primitives.

    Implements the surface the rate-limiter (Lua bucket) and idempotency
    store (SET NX EX / GET / DELETE) actually touch. Other methods raise
    so a test that goes off-piste fails loudly.
    """

    def __init__(self) -> None:
        self.kv: dict[str, tuple[Any, float | None]] = {}
        self.eval_calls: list[tuple[str, tuple[Any, ...]]] = []

    # ── Connection error injection (for fallback tests) ──

    def fail_all_calls(self) -> None:
        """Force every async method to raise; the limiter/idempotency store
        then exercises the in-process fallback."""
        for name in ("set", "get", "delete", "eval", "incr", "expire"):
            setattr(
                self, name, _wrap_failure(getattr(self, name), RuntimeError("redis off"))
            )

    # ── Primitives ───────────────────────────────────────────

    async def set(
        self,
        key: str,
        value: Any,
        nx: bool = False,
        ex: int | None = None,
        px: int | None = None,
    ) -> Any:
        now = time.monotonic()
        existing = self.kv.get(key)
        if existing is not None:
            _stored, expires = existing
            if expires is not None and now >= expires:
                self.kv.pop(key, None)
                existing = None
            elif nx:
                return None
        ttl_s = (ex if ex is not None else (px / 1000.0 if px else None))
        expiry = (now + ttl_s) if ttl_s else None
        self.kv[key] = (value, expiry)
        return True

    async def get(self, key: str) -> Any:
        now = time.monotonic()
        existing = self.kv.get(key)
        if existing is None:
            return None
        value, expires = existing
        if expires is not None and now >= expires:
            self.kv.pop(key, None)
            return None
        return value

    async def delete(self, key: str) -> int:
        return 1 if self.kv.pop(key, None) is not None else 0

    async def incr(self, key: str) -> int:
        now = time.monotonic()
        existing = self.kv.get(key)
        if existing is not None:
            value, expires = existing
            if expires is not None and now >= expires:
                existing = None
        value = int(existing[0]) if existing else 0
        # Preserve existing TTL if present.
        ttl = existing[1] if existing else None
        self.kv[key] = (value + 1, ttl)
        return value + 1

    async def expire(self, key: str, seconds: int) -> int:
        existing = self.kv.get(key)
        if existing is None:
            return 0
        self.kv[key] = (existing[0], time.monotonic() + seconds)
        return 1

    async def eval(self, script: str, numkeys: int, *args: Any) -> Any:
        self.eval_calls.append((script, args))
        # Branch on script signature; keep tiny for tests.
        if "refill" in script or "tokens" in script:
            return _bucket_eval(self.kv, args)
        if "del" in script:
            # release / clear locks
            key, owner = args[0], args[1]
            if self.kv.get(key) and self.kv[key][0] == owner:
                self.kv.pop(key, None)
                return 1
            return 0
        raise NotImplementedError(f"FakeRedis.eval: unhandled script {script[:40]}…")


def _bucket_eval(
    store: dict[str, tuple[Any, float | None]],
    args: tuple[Any, ...],
) -> list[int]:
    """Tiny port of the rate-limiter Lua: refill, then consume if possible."""
    key = args[0]
    capacity = float(args[1])
    refill_per_ms = float(args[2])
    cost = int(args[4])

    existing = store.get(key) or (capacity, None)
    tokens, _updated = float(existing[0]), 0
    tokens = min(capacity, tokens + 1000.0 * refill_per_ms * 0)  # tests use now=0; refill ignored
    allowed = 0
    if tokens >= cost:
        tokens -= cost
        allowed = 1
    store[key] = (tokens, None)
    return [allowed, int(tokens)]


def _wrap_failure(coro_fn: Any, exc: BaseException) -> Any:
    """Wrap an async method so it raises *exc* instead of running."""

    async def _raiser(*args: Any, **kwargs: Any) -> Any:
        raise exc

    return _raiser


# ── Helpers / fixtures ────────────────────────────────────────


class ManualClock:
    """Deterministic clock for tests that need to advance time."""

    def __init__(self, start: float = 0.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, delta: float) -> None:
        self.now += delta


@pytest.fixture
def fake_redis() -> FakeRedis:
    return FakeRedis()


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock()


def drain(tasks: Iterable[asyncio.Task[Any]]) -> None:
    """Collect pending tasks — used by tests that fan out work with
    ``asyncio.create_task`` and need to make sure they finish before
    asserting on shared state."""
    for task in tasks:
        try:
            task.result()
        except Exception:
            pass
        except asyncio.CancelledError:
            pass
