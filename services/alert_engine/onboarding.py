"""Background data refresh + re-analysis for an Alerts monitor.

Called from the Alerts API when a symbol is added (and on manual re-analysis).
It deliberately runs *outside* the HTTP request: a full seven-source refresh
can take tens of seconds when BrsApi is slow, and holding a request open that
long drops the Next.js proxy connection (surfaced to the user as a 500).

The monitor is saved before this task is scheduled, so a failing refresh can
never lose it. The task owns its own DB session and is best-effort throughout.
"""

from __future__ import annotations

import asyncio
from typing import Any

from core.logging import get_logger

logger = get_logger(__name__)

#: Strong references — a bare ``create_task`` may be garbage-collected mid-flight.
_pending: set[asyncio.Task[Any]] = set()
_pending_monitors: set[str] = set()


def schedule_refresh_and_analyze(monitor_id: str, symbol: str,
                                 category: str | None = None) -> bool:
    """Queue a best-effort refresh+re-analysis. Returns False if DB is unavailable."""
    from core.database import async_session_factory

    if async_session_factory is None:
        logger.warning("alert-engine onboarding refresh skipped: database not initialised")
        return False
    if monitor_id in _pending_monitors:
        return False
    _pending_monitors.add(monitor_id)
    task = asyncio.create_task(_refresh_and_analyze(monitor_id, symbol, category),
                               name=f"alert-refresh:{monitor_id}")
    _pending.add(task)
    def cleanup(done):
        _pending.discard(done)
        _pending_monitors.discard(monitor_id)
    task.add_done_callback(cleanup)
    return True


async def _refresh_and_analyze(monitor_id: str, symbol: str, category: str | None) -> None:
    from core.database import async_session_factory
    from services.alert_engine.engine import AlertEngine
    from services.alert_engine.refresh import refresh_symbol_tables

    assert async_session_factory is not None
    report: dict[str, Any] | None = None
    try:
        async with async_session_factory() as session:
            scoped = await AlertEngine.for_active_monitor(session, monitor_id)
            if scoped is None:
                return
            engine, symbol, category = scoped
            try:
                report = await refresh_symbol_tables(session, symbol, category=category, monitor_id=monitor_id)
                await session.commit()
            except Exception:  # noqa: BLE001 — refresh alone must not abort the analysis
                logger.exception("alert-engine onboarding refresh failed for %s", symbol)
                await session.rollback()
            try:
                await engine.analyze(monitor_id, force=True)
                await session.commit()
            except Exception:  # noqa: BLE001 — periodic job will retry
                logger.exception("alert-engine post-refresh analysis failed for %s", symbol)
                await session.rollback()
        if report:
            ok = report.get("ok_sources", 0)
            total = report.get("total_sources", 0)
            logger.info("alert-engine onboarding refresh complete for %s: %d/%d sources",
                        symbol, ok, total)
    except Exception:  # noqa: BLE001 — a background task must never raise silently
        logger.exception("alert-engine onboarding task crashed for %s", symbol)
