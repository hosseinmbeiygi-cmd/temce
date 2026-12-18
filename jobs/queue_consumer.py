"""Execute Redis Stream entries with fenced acknowledgement and legacy list adoption."""

from __future__ import annotations

import asyncio
import json
import secrets
import time
import uuid
from contextlib import suppress
from typing import Any

from core.config import settings
from core.logging import get_logger
from jobs.job_context import JobContext
from jobs.stream_queue import StreamEntry, StreamQueue

logger = get_logger(__name__)

class JobQueueConsumer:
    """Consume and execute job messages from a Redis-backed queue."""

    def __init__(
        self,
        redis_client: Any | None = None,
        queue_name: str | None = None,
        token: str | None = None,
        dispatcher: Any | None = None,
        max_retries: int = 3,
        poll_timeout: int | None = None,
    ) -> None:
        """
        Parameters
        ----------
        redis_client:
            Optional ``redis.asyncio`` client (defaults to the shared
            ``core.cache.get_cache().client`` connection).
        queue_name:
            Redis list to consume (default ``settings.job_queue_name``).
        token:
            Shared auth token (default ``settings.job_queue_token``; empty
            means *no auth* — dev only).
        dispatcher:
            Callable/object with ``async dispatch(job_name, params, context)``
            (defaults to ``job_dispatcher``).
        max_retries:
            Hard-failure retry budget before moving to the dead-letter queue.
        poll_timeout:
            ``BRPOP`` timeout in seconds (default from settings).
        """
        self._client = redis_client
        self._queue_name = queue_name or settings.job_queue_name
        self._dead_queue = settings.job_queue_dead_letter
        self._token = token if token is not None else settings.job_queue_token
        self._dispatcher = dispatcher
        self._max_retries = max_retries
        self._poll_timeout = poll_timeout if poll_timeout is not None else settings.job_queue_consumer_timeout
        self._lease_seconds = settings.job_queue_lease_seconds
        self._worker_id = uuid.uuid4().hex[:12]
        self._stream: StreamQueue | None = None
        self._entry: StreamEntry | None = None

        self._running = False
        self._task: asyncio.Task[Any] | None = None

        # Diagnostics
        self.processed = 0
        self.failed = 0
        self.dead_lettered = 0
        self.rejected_auth = 0
        self._started_at: float = 0.0
        # JOB-05: timestamp of the last periodic orphan-recovery pass.
        self._last_orphan_recovery: float = 0.0
        self._orphan_recovery_interval: float = 60.0
        # JOB-06: backoff policy used in _handle_failure before requeueing.
        from jobs.retry_policy import JobRetryPolicy
        self._retry_policy = JobRetryPolicy(max_retries=max_retries)

    # ── Redis plumbing ────────────────────────────────────────────────

    def _redis(self) -> Any | None:
        if self._client is not None:
            return self._client
        try:
            from core.cache import get_cache

            return get_cache().client
        except Exception:
            return None

    @property
    def is_available(self) -> bool:
        # JOB-02: also gate on job_queue_enabled so WorkerConsumer.start()
        # correctly idles when the flag is false, not just when Redis is down.
        try:
            from core.config import settings as _s
            if not _s.job_queue_enabled:
                return False
        except Exception:
            pass
        return self._redis() is not None

    # ── Lifecycle ─────────────────────────────────────────────────────

    async def start(self) -> None:
        """Begin consuming the queue in the background (no await on stop)."""
        if self._running:
            return
        self._running = True
        self._started_at = time.monotonic()
        self._task = asyncio.create_task(self._consume_loop())
        logger.info(
            "JobQueueConsumer started on %s (dead=%s, auth=%s)",
            self._queue_name, self._dead_queue,
            "on" if self._token else "OFF",
        )

    async def stop(self) -> None:
        """Stop consuming and wait for the current iteration to finish."""
        self._running = False
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        logger.info("JobQueueConsumer stopped (processed=%d failed=%d)", self.processed, self.failed)

    async def _consume_loop(self) -> None:
        client = self._redis()
        if client is None:
            logger.warning("Redis unavailable at worker startup")
            return
        stream = StreamQueue(client, self._queue_name, self._dead_queue, self._worker_id, self._lease_seconds)
        self._stream = stream
        group_ready = False
        while self._running:
            try:
                if not group_ready:
                    await stream.ensure_group()
                    group_ready = True
                now = time.monotonic()
                if now - self._last_orphan_recovery >= self._orphan_recovery_interval:
                    await stream.recover_legacy_workers()
                    self._last_orphan_recovery = now
                entry = await stream.claim(self._poll_timeout)
                if entry is None:
                    continue
                self._entry = entry
                heartbeat = asyncio.create_task(stream.heartbeat(entry))
                try:
                    if await self._handle_message(entry.payload) and self._entry is not None:
                        await stream.settle(entry)
                finally:
                    self._entry = None
                    heartbeat.cancel()
                    with suppress(asyncio.CancelledError):
                        await heartbeat
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                group_ready = False
                logger.error("Queue consumer iteration failed (%s)", type(exc).__name__)
                await asyncio.sleep(1)

    async def _handle_message(self, raw: str | bytes) -> bool:
        """Handle a single message and return True when the message should be ACKed.

        Returns False only when the message MUST stay in the processing list
        (requeue/dead-letter Redis write failed) so the orphan recovery can
        pick it up.  Malformed or auth-rejected messages are always ACKed to
        prevent poison-pill re-processing.
        """
        try:
            payload = json.loads(raw)
        except (ValueError, TypeError, UnicodeError):
            logger.error("JobQueueConsumer: malformed message dropped")
            self.failed += 1
            return True  # Drop the undecodable message; ACK so it doesn't block.

        if not isinstance(payload, dict):
            self.failed += 1
            return True
        supplied = payload.get("token")
        if self._token and (not isinstance(supplied, str) or not secrets.compare_digest(
            supplied.encode(), self._token.encode()
        )):
            logger.warning("Rejected unauthenticated job")
            self.rejected_auth += 1
            return True

        job_name = payload.get("job_name")
        params = payload.get("params", {})
        job_id = payload.get("job_id")
        attempt = payload.get("attempt", 1)
        if (not isinstance(job_name, str) or not job_name or not isinstance(params, dict)
                or not isinstance(job_id, str) or not job_id
                or type(attempt) is not int or attempt < 1):
            logger.error("Dropped invalid job envelope")
            self.failed += 1
            return True
        if self._entry is not None:
            attempt += self._entry.deliveries - 1
            if attempt > self._max_retries:
                return await self._handle_failure(payload, job_name, "worker visibility timeout", attempt)

        logger.info("Consuming job %s (id=%s attempt=%d)", job_name, job_id, attempt)
        context = JobContext(job_id=job_id or "", job_name=job_name, params=params)

        try:
            result = await self._dispatch(job_name, params, context)
        except Exception as e:  # noqa: BLE001
            logger.error("Job %s crashed (%s)", job_name, type(e).__name__)
            error = type(e).__name__
            # JOB-04: propagate failure to _handle_failure which may raise if
            # the requeue/dead-letter Redis write fails — caller then keeps the
            # message in the processing list.
            return await self._handle_failure(payload, job_name, error, attempt)

        if result is not None and result.success:
            self.processed += 1
            return True

        if getattr(result, "skipped", False):
            logger.info("Job %s skipped: %s", job_name, getattr(result, "message", ""))
            self.processed += 1
            return True

        if getattr(result, "cancelled", False):
            logger.info("Job %s cancelled cooperatively", job_name)
            self.processed += 1
            return True

        error = getattr(result, "error", "") or ""
        # A lock/duplicate failure means another worker already handled the job:
        # benign, ACK without retrying or dead-lettering (JOB-05).
        if "Lock not acquired" in error or error == "Duplicate job":
            logger.info("Job %s skipped: another worker holds the lock", job_name)
            self.processed += 1
            return True
        # Job exceptions can include upstream URLs or credentials. Keep the
        # diagnostic text in the dead-letter but strip secret-bearing patterns.
        from core.utils import safe_error_message

        reason = safe_error_message(Exception(error), default_message="job execution failed")
        return await self._handle_failure(payload, job_name, reason, attempt)

    async def _dispatch(self, job_name: str, params: dict[str, Any], context: JobContext) -> Any:
        dispatcher = self._dispatcher
        if dispatcher is None:
            from jobs.job_dispatcher import job_dispatcher

            dispatcher = job_dispatcher
        return await dispatcher.dispatch(job_name, params=params, context=context)

    # ── Retry / dead-letter ───────────────────────────────────────────

    async def _handle_failure(self, payload: dict[str, Any], job_name: str, error: str, attempt: int) -> bool:
        """Route a hard failure to retry or dead-letter.

        Returns True when the message was safely placed elsewhere (ACK ok),
        False when the Redis write failed and the message must stay in the
        processing list for orphan recovery.
        """
        try:
            if attempt < self._max_retries:
                # JOB-06: apply exponential backoff with jitter before requeueing
                # so a transient 30s DB/network outage doesn't burn all retries.
                await self._retry_policy.wait(payload["job_id"])
                await self._retry_policy.record_retry(payload["job_id"])
                await self._requeue(payload, attempt + 1)
                logger.warning("Job %s requeued (attempt %d) — %s", job_name, attempt + 1, error)
            else:
                await self._retry_policy.clear_retries(payload["job_id"])
                await self._dead_letter(payload, error)
                logger.error("Job %s dead-lettered after %d attempts: %s", job_name, attempt, error)
            self.failed += 1
            return True  # Safely placed; ACK the original message.
        except Exception as re:  # noqa: BLE001
            logger.error("Job %s requeue/dead-letter failed (%s) — message kept in processing", job_name, type(re).__name__)
            self.failed += 1
            return False  # Leave the message for orphan recovery.

    async def _requeue(self, payload: dict[str, Any], attempt: int) -> None:
        """Put the message back on the *main* queue so any worker retries it."""
        client = self._redis()
        if client is None:
            raise RuntimeError("Redis unavailable — cannot requeue")
        payload["attempt"] = attempt
        serialized = json.dumps(payload, ensure_ascii=False, default=str)
        if self._stream is not None and self._entry is not None:
            await self._stream.settle(self._entry, "retry", serialized)
            self._entry = None
        else:
            await client.lpush(self._queue_name, serialized)

    async def _dead_letter(self, payload: dict[str, Any], error: str) -> None:
        client = self._redis()
        if client is None:
            raise RuntimeError("Redis unavailable — cannot dead-letter")
        payload["error"] = error
        payload["dead_lettered_at"] = time.time()
        payload.pop("token", None)
        serialized = json.dumps(payload, ensure_ascii=False, default=str)
        if self._stream is not None and self._entry is not None:
            await self._stream.settle(self._entry, "dead", serialized)
            self._entry = None
        else:
            await client.lpush(self._dead_queue, serialized)
        self.dead_lettered += 1
        # The scheduled DeadQueueMonitorJob is the sole notifier for queue depth.

    # ── Diagnostics ───────────────────────────────────────────────────

    def stats(self) -> dict[str, Any]:
        """Return consumer diagnostics."""
        uptime_s = time.monotonic() - self._started_at if self._started_at else 0.0
        return {
            "running": self._running,
            "queue": self._queue_name,
            "processed": self.processed,
            "failed": self.failed,
            "dead_lettered": self.dead_lettered,
            "rejected_auth": self.rejected_auth,
            "uptime_s": round(uptime_s, 1),
        }


# ── Singleton ────────────────────────────────────────────────────────

_consumer: JobQueueConsumer | None = None


def get_job_queue_consumer() -> JobQueueConsumer:
    """Get or create the global JobQueueConsumer singleton."""
    global _consumer
    if _consumer is None:
        _consumer = JobQueueConsumer()
    return _consumer
