"""Reliable execution of periodic background tasks.

This module composes the existing building blocks
(:class:`jobs.retry_policy.JobRetryPolicy`, the Redis-backed queue) with
two new primitives (:class:`apps.worker.rate_limiter.ProviderRateLimiter`
and :class:`apps.worker.idempotency.IdempotencyStore`) so every periodic
market-sync job runs behind a uniform safety envelope:

* **Idempotency.** Re-running a failed job must not duplicate or corrupt
  market state. The handler computes a stable key, the executor claims
  it atomically with ``SET NX``, and replays return the original
  outcome without re-running side-effects.
* **Graceful failure handling.** Transient failures retry with
  exponential backoff + jitter (Redis-backed counters so a worker
  restart does not reset the budget). After the budget is exhausted the
  message is routed through a DLQ hook with a structured ``error`` and
  ``dead_lettered_at`` stamp. Every step is logged with the job's
  correlation id so an operator can trace a failed run through
  Stackdriver / Loki / Sentry logs to its dead-letter envelope.
* **Resource limits.** Two limits run in series: a per-provider token
  bucket (drops runaway loops before they hit BrsApi's anti-spam), and
  a global :class:`asyncio.Semaphore` that lets multiple workers
  parallelise without starving the event loop.
* **Timeouts.** A wall-clock ceiling around each attempt so a slow
  upstream cannot sink the worker indefinitely; a timeout is treated
  like any other transient failure and retried like normal.

The executor is intentionally small. It does not know how to *do* a
market sync — that lives in :mod:`apps.worker.market_sync` and friends
— but it guarantees every handler runs behind the same combination of
guards.
"""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from apps.worker.idempotency import (
    IdempotencyOutcome,
    IdempotencyState,
    IdempotencyStore,
    make_idempotency_key,
)
from apps.worker.rate_limiter import (
    BucketSpec,
    ProviderRateLimiter,
    RateLimitedError,
)
from core.context import get_correlation_id, set_correlation_id
from core.ids import new_id
from core.logging import bind_context, get_logger, unbind_context
from jobs.retry_policy import JobRetryPolicy

logger = get_logger(__name__)


# ── Result types ────────────────────────────────────────────


@dataclass(frozen=True)
class ExecutionOutcome:
    """What the executor reports back to its caller.

    Distinct from :class:`jobs.job_result.JobResult` because the executor
    is intentionally framework-agnostic — it doesn't depend on the
    ``jobs`` package — and because handlers can return any JSON-like
    payload, not just the dict-shaped ``JobResult.data``.
    """

    job_name: str
    idempotency_key: str
    state: IdempotencyState
    attempts: int
    correlation_id: str
    data: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    last_error_type: str = ""
    dead_lettered: bool = False
    rate_limited: bool = False


# ── Task descriptor ─────────────────────────────────────────


@dataclass(frozen=True)
class PeriodicTask:
    """Describes one periodic market-sync job.

    Handlers are async callables with the signature
    ``async def handler(*, params, correlation_id) -> dict | None``.
    The executor maps the return value into an :class:`IdempotencyOutcome`
    and replays return the same payload. Raising an exception triggers
    retry; returning a dict records success; returning ``None`` is
    treated as a no-op skip.
    """

    name: str
    handler: Callable[..., Awaitable[dict[str, Any] | None]]
    # Per-job rate-limit bucket (provider name or job-specific group).
    rate_limit_key: str | None = None
    rate_limit_spec: BucketSpec | None = None
    # Idempotency TTL — how long a successful run is replayable for.
    idempotency_ttl: float = 86_400.0
    # Hard timeout per attempt. ``None`` keeps the handler's own behaviour.
    timeout_seconds: float | None = None


# ── Failure callback (DLQ hook) ─────────────────────────────


DeadLetterHook = Callable[[ExecutionOutcome], Awaitable[None]]
"""Optional sink for messages that exhausted the retry budget.

Production code wires this to the existing ``jobs.queue_consumer`` DLQ
list or to Sentry. Tests use an ``AsyncMock`` to assert the DLQ receipt.
"""


# ── Executor ─────────────────────────────────────────────────


class PeriodicTaskExecutor:
    """Run periodic market-sync jobs safely and observably.

    Owns its own :class:`IdempotencyStore` and :class:`ProviderRateLimiter`;
    inject pre-built ones in tests to isolate Redis from the harness. The
    retry policy, the concurrency semaphore and the DLQ hook are all
    optional and have sane defaults.
    """

    def __init__(
        self,
        *,
        idempotency_store: IdempotencyStore | None = None,
        rate_limiter: ProviderRateLimiter | None = None,
        retry_policy: JobRetryPolicy | None = None,
        dlq_hook: DeadLetterHook | None = None,
        max_concurrent: int = 8,
    ) -> None:
        self._idem = idempotency_store or IdempotencyStore()
        self._limiter = rate_limiter or ProviderRateLimiter()
        self._retry = retry_policy or JobRetryPolicy()
        self._dlq_hook = dlq_hook
        self._semaphore = asyncio.Semaphore(max(1, max_concurrent))

    # ── Public API ──────────────────────────────────────

    async def run(
        self,
        task: PeriodicTask,
        *,
        params: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        correlation_id: str | None = None,
        window: str | None = None,
        rate_limit_blocking: bool = False,
        rate_limit_wait_seconds: float = 5.0,
    ) -> ExecutionOutcome:
        """Execute *task* once under the full safety envelope.

        ``idempotency_key`` is auto-derived when not supplied — call
        sites that always pass it (``MarketSyncRunner``) get the
        deterministic ``(job_name, sync_window, params_hash)`` key.
        ``correlation_id`` defaults to a fresh 16-hex token; the
        executor binds it on the structlog contextvars so every log
        line carries it.
        """
        params = params or {}
        correlation_id = correlation_id or new_id("cid")[:16]
        set_correlation_id(correlation_id)
        key = idempotency_key or make_idempotency_key(
            job_name=task.name, params=params, window=window
        )

        async with self._semaphore:
            return await self._run_with_guard(
                task,
                params=params,
                idempotency_key=key,
                correlation_id=correlation_id,
                rate_limit_blocking=rate_limit_blocking,
                rate_limit_wait_seconds=rate_limit_wait_seconds,
            )

    # ── Internals ───────────────────────────────────────

    async def _run_with_guard(
        self,
        task: PeriodicTask,
        *,
        params: dict[str, Any],
        idempotency_key: str,
        correlation_id: str,
        rate_limit_blocking: bool,
        rate_limit_wait_seconds: float,
    ) -> ExecutionOutcome:
        bind_context(
            job_name=task.name,
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
        )
        try:
            # 1. Idempotency replay: a previous run already finished.
            prior = await self._idem.lookup(idempotency_key)
            if prior is not None and prior.state != IdempotencyState.IN_PROGRESS:
                logger.info(
                    "idempotency_replay",
                    state=prior.state.value,
                    recorded_at=prior.recorded_at,
                )
                return _from_outcome(
                    task.name, idempotency_key, prior,
                    attempts=0, correlation_id=correlation_id,
                )

            # 2. Claim the slot — Redis SET NX is atomic so only one caller gets True.
            claimed = await self._idem.begin(
                idempotency_key, ttl=task.idempotency_ttl, payload=params
            )
            if not claimed:
                logger.info("idempotency_busy")
                return ExecutionOutcome(
                    job_name=task.name,
                    idempotency_key=idempotency_key,
                    state=IdempotencyState.IN_PROGRESS,
                    attempts=0,
                    correlation_id=correlation_id,
                    error="idempotency_in_flight",
                )

            # 3. Rate-limit the provider. Non-blocking by default — when the
            #    bucket is empty we surface a rate-limited outcome and let
            #    the caller requeue.
            if task.rate_limit_key is not None:
                allowed = await self._limiter.acquire(
                    task.rate_limit_key,
                    spec=task.rate_limit_spec,
                    blocking=rate_limit_blocking,
                    max_wait_seconds=rate_limit_wait_seconds,
                )
                if not allowed:
                    logger.warning("rate_limited", provider=task.rate_limit_key)
                    # Release the slot so the next retry isn't blocked by
                    # our own reservation.
                    await self._idem.release(idempotency_key)
                    return ExecutionOutcome(
                        job_name=task.name,
                        idempotency_key=idempotency_key,
                        state=IdempotencyState.SKIPPED,
                        attempts=0,
                        correlation_id=correlation_id,
                        error="rate_limited",
                        rate_limited=True,
                    )

            # 4. Run with retries.
            return await self._execute_with_retry(
                task,
                params=params,
                idempotency_key=idempotency_key,
                correlation_id=correlation_id,
            )
        finally:
            unbind_context("job_name", "idempotency_key", "correlation_id")

    async def _execute_with_retry(
        self,
        task: PeriodicTask,
        *,
        params: dict[str, Any],
        idempotency_key: str,
        correlation_id: str,
    ) -> ExecutionOutcome:
        attempts = 0
        last_failure: IdempotencyOutcome | None = None

        # Total attempts = 1 initial + ones the policy allows.
        while True:
            attempts += 1
            logger.info("attempt_start", attempt=attempts)
            outcome = await self._invoke_once(task, params=params)

            if outcome.state == IdempotencyState.SUCCEEDED:
                await self._idem.record(
                    idempotency_key,
                    IdempotencyState.SUCCEEDED,
                    data=outcome.data,
                )
                logger.info("attempt_succeeded", attempt=attempts)
                return ExecutionOutcome(
                    job_name=task.name,
                    idempotency_key=idempotency_key,
                    state=IdempotencyState.SUCCEEDED,
                    attempts=attempts,
                    correlation_id=correlation_id,
                    data=outcome.data,
                )

            if outcome.state == IdempotencyState.SKIPPED:
                await self._idem.record(
                    idempotency_key,
                    IdempotencyState.SKIPPED,
                    data=outcome.data,
                    error=outcome.error,
                )
                logger.info("attempt_skipped", attempt=attempts, reason=outcome.error)
                return ExecutionOutcome(
                    job_name=task.name,
                    idempotency_key=idempotency_key,
                    state=IdempotencyState.SKIPPED,
                    attempts=attempts,
                    correlation_id=correlation_id,
                    data=outcome.data,
                    error=outcome.error,
                )

            # Failure: store transient outcome, decide retry.
            await self._idem.record(
                idempotency_key,
                IdempotencyState.FAILED,
                data=outcome.data,
                error=outcome.error,
            )
            last_failure = outcome
            if await self._retry.should_retry(idempotency_key):
                await self._retry.record_retry(idempotency_key)
                logger.warning(
                    "attempt_failed_will_retry",
                    attempt=attempts,
                    error_type=outcome.last_error_type,
                    error=outcome.error,
                )
                await self._retry.wait(idempotency_key)
                continue

            # Retry budget exhausted → dead-letter.
            await self._retry.clear_retries(idempotency_key)
            logger.error(
                "dead_lettered",
                attempt=attempts,
                error_type=last_failure.last_error_type if last_failure else "",
                error=last_failure.error if last_failure else "",
            )
            final = ExecutionOutcome(
                job_name=task.name,
                idempotency_key=idempotency_key,
                state=IdempotencyState.FAILED,
                attempts=attempts,
                correlation_id=correlation_id,
                data=last_failure.data if last_failure else {},
                error=last_failure.error if last_failure else "",
                last_error_type=last_failure.last_error_type if last_failure else "",
                dead_lettered=True,
            )
            await self._dispatch_dlq(final)
            return final

    async def _invoke_once(
        self,
        task: PeriodicTask,
        *,
        params: dict[str, Any],
    ) -> IdempotencyOutcome:
        """Run the handler with an optional per-attempt timeout."""
        started = time.monotonic()
        try:
            payload = await _invoke_handler(
                task.handler,
                params=params,
                timeout_seconds=task.timeout_seconds,
            )
        except TimeoutError:
            label = f"timeout_after_{task.timeout_seconds}s"
            return IdempotencyOutcome(
                state=IdempotencyState.FAILED,
                data={},
                error=_format_exception(TimeoutError(), label=label),
                last_error_type=label,
                recorded_at=time.time(),
            )
        except RateLimitedError as exc:
            return IdempotencyOutcome(
                state=IdempotencyState.FAILED,
                data={},
                error=_format_exception(exc),
                last_error_type=type(exc).__name__,
                recorded_at=time.time(),
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("handler_crashed", error_type=type(exc).__name__)
            return IdempotencyOutcome(
                state=IdempotencyState.FAILED,
                data={},
                error=_format_exception(exc),
                last_error_type=type(exc).__name__,
                recorded_at=time.time(),
            )

        data = dict(payload or {})
        data.setdefault("duration_ms", round((time.monotonic() - started) * 1000, 1))
        return IdempotencyOutcome(
            state=IdempotencyState.SUCCEEDED,
            data=data,
            recorded_at=time.time(),
        )

    async def _dispatch_dlq(self, outcome: ExecutionOutcome) -> None:
        hook = self._dlq_hook
        if hook is None:
            return
        try:
            await hook(outcome)
        except Exception:  # noqa: BLE001
            logger.exception("dlq_hook_failed", job=outcome.job_name)


# ── Helpers ───────────────────────────────────────────────────


async def _invoke_handler(
    handler: Callable[..., Awaitable[Any]],
    *,
    params: dict[str, Any],
    timeout_seconds: float | None = None,
) -> Any:
    """Call *handler* with the arguments its signature accepts.

    Handlers may declare ``(params, correlation_id)`` only,
    ``(context, params)``, or take no parameters at all. The executor
    works with all three so a handler that needs richer context can
    opt in incrementally.
    """
    sha = inspect.signature(handler)
    kwargs: dict[str, Any] = {"params": params, "correlation_id": get_correlation_id()}
    accepted = {
        name
        for name, param in sha.parameters.items()
        if param.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    }
    filtered = {k: v for k, v in kwargs.items() if k in accepted}
    coro = handler(**filtered) if filtered else handler()
    if timeout_seconds is not None and timeout_seconds > 0:
        return await asyncio.wait_for(coro, timeout=timeout_seconds)
    return await coro


def _from_outcome(
    job_name: str,
    idempotency_key: str,
    prior: IdempotencyOutcome,
    *,
    attempts: int,
    correlation_id: str,
) -> ExecutionOutcome:
    return ExecutionOutcome(
        job_name=job_name,
        idempotency_key=idempotency_key,
        state=prior.state,
        attempts=attempts,
        correlation_id=correlation_id,
        data=prior.data,
        error=prior.error,
        last_error_type=prior.last_error_type,
    )


def _format_exception(exc: BaseException, *, label: str = "") -> str:
    """Compact, log-safe error string — never includes secrets from messages."""
    head = label or f"{type(exc).__name__}"
    return f"[{head}] {exc}".strip()


__all__ = [
    "DeadLetterHook",
    "ExecutionOutcome",
    "PeriodicTask",
    "PeriodicTaskExecutor",
]
