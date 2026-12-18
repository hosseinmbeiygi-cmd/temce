from __future__ import annotations

import asyncio

from apps.worker.consumer import WorkerConsumer
from core.config import settings
from core.logging import get_logger

logger = get_logger(__name__)


class WorkerApp:
    def __init__(self) -> None:
        self._running = False
        self._stop_requested = asyncio.Event()
        self._finished = asyncio.Event()
        self._startup_task: asyncio.Task[None] | None = None
        self.consumer = WorkerConsumer()

    def _register_jobs(self) -> None:
        """Populate the process-local job registries used by the dispatcher.

        Registries are per-process objects. ``SchedulerApp.start`` populates
        them in the scheduler process only, so a worker started on its own
        resolved every queue message to ``Job <name> not found`` and the work
        was retried into the dead-letter queue.
        """
        from brsapi.jobs.registry import register_all_brsapi_jobs
        from jobs import definitions as job_definitions
        from jobs.registry import job_registry

        job_registry.register_module(job_definitions)
        brsapi_registry = register_all_brsapi_jobs()
        logger.info(
            "Worker registered %d job classes and %d BrsApi jobs",
            len(job_registry.list_names()),
            len(brsapi_registry.all),
        )

    @staticmethod
    async def _wait_before_retry(delay: float) -> None:
        await asyncio.sleep(delay)

    async def _start_consumer_with_retry(self) -> None:
        from core.cache import get_cache

        delay = 1.0
        while not self._stop_requested.is_set():
            try:
                await get_cache().initialize()
            except Exception as exc:  # noqa: BLE001 - a temporary outage must not strand the worker
                logger.warning("Worker Redis initialization failed (%s)", type(exc).__name__)

            if self._stop_requested.is_set():
                return
            # Cache initialization can return normally with no usable client.
            if self.consumer.consumer.is_available:
                await self.consumer.start()
                return

            logger.warning("Worker waiting %.0fs before retrying Redis startup", delay)
            await self._wait_before_retry(delay)
            delay = min(delay * 2, 30.0)

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._stop_requested.clear()
        self._finished.clear()
        logger.info("Worker started")

        try:
            self._register_jobs()
            if settings.job_queue_enabled:
                self._startup_task = asyncio.create_task(
                    self._start_consumer_with_retry(), name="temce-worker-queue-startup"
                )
                try:
                    await self._startup_task
                except asyncio.CancelledError:
                    if not self._stop_requested.is_set():
                        raise
            else:
                logger.info("Job queue mode disabled; worker idle")

            await self._stop_requested.wait()
        finally:
            try:
                await self.consumer.stop()
            finally:
                self._startup_task = None
                self._running = False
                self._finished.set()
                logger.info("Worker stopped")

    async def stop(self) -> None:
        if not self._running:
            return
        if not self._stop_requested.is_set():
            self._stop_requested.set()
            if self._startup_task is not None and not self._startup_task.done():
                self._startup_task.cancel()
        await self._finished.wait()
