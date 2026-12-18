"""Background worker package — consumer plus reliable execution primitives.

Public surface:

* :class:`WorkerApp` — long-running process that consumes the queue and
  dispatches messages through the ``JobDispatcher``.
* :class:`PeriodicTaskExecutor` — runs idempotent, rate-limited background
  tasks with retries, exponential backoff and a DLQ hook.
* :class:`ProviderRateLimiter` — token bucket that throttles external
  providers across processes (Redis via Lua, in-process fallback).
* :class:`IdempotencyStore` — Redis-backed reservation store so retries
  cannot duplicate downstream side effects.
* :func:`register_default_market_sync_tasks` — registers the periodic
  Tehran-market sync tasks on a registry that the executor can pull from.
"""

from apps.worker.app import WorkerApp
from apps.worker.executor import (
    ExecutionOutcome,
    PeriodicTask,
    PeriodicTaskExecutor,
)
from apps.worker.idempotency import (
    IdempotencyOutcome,
    IdempotencyState,
    IdempotencyStore,
    make_idempotency_key,
)
from apps.worker.market_sync import (
    register_default_market_sync_tasks,
)
from apps.worker.rate_limiter import (
    BucketSpec,
    ProviderRateLimiter,
    RateLimitedError,
)

__all__ = [
    "BucketSpec",
    "ExecutionOutcome",
    "IdempotencyOutcome",
    "IdempotencyState",
    "IdempotencyStore",
    "PeriodicTask",
    "PeriodicTaskExecutor",
    "ProviderRateLimiter",
    "RateLimitedError",
    "WorkerApp",
    "make_idempotency_key",
    "register_default_market_sync_tasks",
]
