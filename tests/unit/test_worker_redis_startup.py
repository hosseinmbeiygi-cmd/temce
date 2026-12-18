"""Drive actual WorkerApp boot/shutdown with Redis and time represented by fixtures."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from apps.worker.app import WorkerApp
from apps.worker.consumer import WorkerConsumer
from core.config import settings

pytestmark = pytest.mark.asyncio


class ProbeConsumer:
    def __init__(self) -> None:
        self.is_available = False
        self.started = asyncio.Event()
        self.starts = 0
        self.stops = 0

    async def start(self) -> None:
        self.starts += 1
        self.started.set()

    async def stop(self) -> None:
        self.stops += 1


def _app(monkeypatch: pytest.MonkeyPatch, *, enabled: bool = True):
    monkeypatch.setattr(settings, "job_queue_enabled", enabled)
    worker = WorkerApp()
    registered = asyncio.Event()
    monkeypatch.setattr(worker, "_register_jobs", registered.set)
    probe = ProbeConsumer()
    worker.consumer = WorkerConsumer(consumer=probe)  # type: ignore[arg-type]
    return worker, probe, registered


def _cache(monkeypatch: pytest.MonkeyPatch, initialize: AsyncMock) -> None:
    monkeypatch.setattr("core.cache.get_cache", lambda: SimpleNamespace(initialize=initialize))


async def _finish(worker: WorkerApp, task: asyncio.Task[None]) -> None:
    """Reap even the pre-fix task when a negative test exposes an idle worker."""
    try:
        await asyncio.wait_for(worker.stop(), timeout=1)
    finally:
        if not task.done():
            task.cancel()
        with suppress(asyncio.CancelledError):
            await task


async def test_worker_retries_redis_startup_then_starts_consumer_once(monkeypatch: pytest.MonkeyPatch) -> None:
    worker, probe, _ = _app(monkeypatch)
    attempts = 0
    delayed: list[float] = []

    async def initialize() -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ConnectionError("fixture: Redis unavailable at boot")
        probe.is_available = True

    async def retry_delay(delay: float) -> None:
        delayed.append(delay)

    _cache(monkeypatch, AsyncMock(side_effect=initialize))
    monkeypatch.setattr(worker, "_wait_before_retry", retry_delay, raising=False)
    task = asyncio.create_task(worker.start())
    try:
        await asyncio.wait_for(probe.started.wait(), timeout=1)
        # A concurrent second start must not initialize or spawn another consumer.
        await asyncio.wait_for(worker.start(), timeout=1)
        assert attempts == 2
        assert delayed == [1]
        assert probe.starts == 1
    finally:
        await _finish(worker, task)
    assert probe.stops == 1


async def test_worker_null_cache_backoff_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    worker, probe, _ = _app(monkeypatch)
    delays: list[float] = []

    async def initialize() -> None:
        # CacheService may return without raising yet still provide no client.
        probe.is_available = len(delays) >= 7

    async def retry_delay(delay: float) -> None:
        delays.append(delay)

    mock = AsyncMock(side_effect=initialize)
    _cache(monkeypatch, mock)
    monkeypatch.setattr(worker, "_wait_before_retry", retry_delay, raising=False)
    task = asyncio.create_task(worker.start())
    try:
        await asyncio.wait_for(probe.started.wait(), timeout=1)
        assert mock.await_count == 8
        assert delays == [1, 2, 4, 8, 16, 30, 30]
        assert probe.starts == 1
    finally:
        await _finish(worker, task)


async def test_worker_stop_cancels_retry_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    worker, probe, _ = _app(monkeypatch)
    sleeping = asyncio.Event()
    cancelled = asyncio.Event()

    async def retry_delay(_delay: float) -> None:
        sleeping.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    initialize = AsyncMock()
    _cache(monkeypatch, initialize)
    monkeypatch.setattr(worker, "_wait_before_retry", retry_delay, raising=False)
    task = asyncio.create_task(worker.start())
    try:
        await asyncio.wait_for(sleeping.wait(), timeout=1)
        await asyncio.wait_for(worker.stop(), timeout=1)
        await asyncio.wait_for(task, timeout=1)
        assert cancelled.is_set()
        assert initialize.await_count == 1
        assert probe.starts == 0
        assert probe.stops == 1
    finally:
        await _finish(worker, task)


async def test_worker_stop_cancels_inflight_broker_initialization(monkeypatch: pytest.MonkeyPatch) -> None:
    worker, probe, _ = _app(monkeypatch)
    entering = asyncio.Event()
    cancelled = asyncio.Event()

    async def initialize() -> None:
        entering.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    _cache(monkeypatch, AsyncMock(side_effect=initialize))
    task = asyncio.create_task(worker.start())
    try:
        await asyncio.wait_for(entering.wait(), timeout=1)
        await asyncio.wait_for(worker.stop(), timeout=1)
        assert cancelled.is_set()
        await asyncio.wait_for(task, timeout=1)
        assert probe.starts == 0
        assert probe.stops == 1
    finally:
        await _finish(worker, task)


async def test_disabled_worker_does_not_start_or_retry_consumer(monkeypatch: pytest.MonkeyPatch) -> None:
    worker, probe, registered = _app(monkeypatch, enabled=False)
    initialize = AsyncMock(side_effect=ConnectionError("fixture: Redis unavailable"))
    delay = AsyncMock()
    _cache(monkeypatch, initialize)
    monkeypatch.setattr(worker, "_wait_before_retry", delay, raising=False)
    task = asyncio.create_task(worker.start())
    try:
        await asyncio.wait_for(registered.wait(), timeout=1)
        assert probe.starts == 0
        assert initialize.await_count <= 1
        delay.assert_not_awaited()
    finally:
        await _finish(worker, task)


async def test_worker_can_restart_without_duplicate_consumers(monkeypatch: pytest.MonkeyPatch) -> None:
    worker, probe, _ = _app(monkeypatch)

    async def initialize() -> None:
        probe.is_available = True

    init = AsyncMock(side_effect=initialize)
    _cache(monkeypatch, init)
    for _ in range(2):
        probe.started.clear()
        task = asyncio.create_task(worker.start())
        try:
            await asyncio.wait_for(probe.started.wait(), timeout=1)
            await asyncio.wait_for(worker.stop(), timeout=1)
            await asyncio.wait_for(task, timeout=1)
        finally:
            if not task.done():
                await _finish(worker, task)
    assert probe.starts == 2
    assert probe.stops == 2
    assert init.await_count == 2

