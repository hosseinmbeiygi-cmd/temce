from __future__ import annotations

import asyncio
from datetime import datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from core.logging import get_logger
from jobs.market_hours import (
    is_market_holiday_calendar_covered,
    is_market_holiday_calendar_verified,
    load_market_holidays,
)

from .config import IngestionConfig

logger = get_logger(__name__)


class MarketScheduler:
    def __init__(self, config: IngestionConfig) -> None:
        self._config = config
        self._running = False
        self._tasks: list[asyncio.Task[Any]] = []
        self._callbacks: list[Any] = []

    def on_tick(self, callback: Any) -> None:
        self._callbacks.append(callback)

    async def start(self) -> None:
        self._running = True
        self._tasks.append(asyncio.create_task(self._run_loop()))
        logger.info("Scheduler started (interval=%ds)", self._config.scheduler_interval_seconds)

    async def stop(self) -> None:
        self._running = False
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        logger.info("Scheduler stopped")

    async def _run_loop(self) -> None:
        import time as _time
        while self._running:
            tick_start = _time.monotonic()
            if self._in_market_hours():
                for cb in self._callbacks:
                    try:
                        await cb()
                    except Exception:
                        logger.exception("Scheduler callback failed")
            else:
                logger.debug("Outside market hours, skipping tick")
            # ING-03: sleep only the REMAINING portion of the interval so that
            # slow callbacks do not cause ticks to drift further and further
            # apart.  When callbacks exceed the interval, sleep is 0 (no
            # negative sleep) and the next tick fires immediately.
            elapsed = _time.monotonic() - tick_start
            remaining = max(0.0, self._config.scheduler_interval_seconds - elapsed)
            if elapsed > self._config.scheduler_interval_seconds:
                logger.warning(
                    "Scheduler tick took %.1fs (interval=%ds) — next tick fires immediately",
                    elapsed,
                    self._config.scheduler_interval_seconds,
                )
            await asyncio.sleep(remaining)

    def _in_market_hours(self, now: datetime | None = None) -> bool:
        if not self._config.market_hours_enabled:
            return True
        # ING-11: ZoneInfo handles the configured Tehran timezone.  Ingestion
        # is market-sensitive, so an unknown calendar must never release a
        # provider request and burn the shared BrsApi budget.
        try:
            tz = ZoneInfo(self._config.market_timezone)
            current = now or datetime.now(tz)
            current = current.replace(tzinfo=tz) if current.tzinfo is None else current.astimezone(tz)
            if current.weekday() in {3, 4}:  # Thursday and Friday
                return False
            if not is_market_holiday_calendar_verified():
                return False
            if not is_market_holiday_calendar_covered(current.date()):
                return False
            if current.date() in load_market_holidays():
                return False
            current_time = current.time()
            open_t = time.fromisoformat(self._config.market_open)
            close_t = time.fromisoformat(self._config.market_close)
            if open_t <= close_t:
                return open_t <= current_time <= close_t
            return current_time >= open_t or current_time <= close_t
        except Exception:  # noqa: BLE001 — unknown market status fails closed
            logger.warning("Ingestion market-hours check failed; skipping tick", exc_info=True)
            return False
