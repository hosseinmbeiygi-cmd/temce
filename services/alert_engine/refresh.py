"""One-shot data refresh when an instrument enters Alerts.

The alert engine itself is read-only: it never calls the provider, so its
freshness is bounded by whatever the periodic BrsApi jobs already stored. That
is fine for continuous monitoring, but a symbol that is *just added* can still
be rejected as ``insufficient_data`` because its per-symbol feeds (history,
NAV, disclosures) have never been fetched. This module closes that gap with a
single, targeted, best-effort refresh of exactly the seven tables the engine
reads:

    brsapi_symbol_snapshots      ← AllSymbols.php (market-wide)
    brsapi_symbol_details        ← Symbol.php     (symbol-scoped)
    brsapi_historical_daily      ← History.php    (symbol-scoped)
    brsapi_nav_records           ← Nav.php        (symbol-scoped, funds)
    brsapi_option_snapshots      ← Option.php     (market-wide)
    brsapi_index_values          ← Index.php      (market-wide)
    brsapi_codal_announcements   ← Announcement.php?l18 (symbol-scoped)

Design rules (deliberate — see tests):

* Each source is isolated: a quota exhaustion, open circuit breaker, or a bad
  payload on one endpoint never prevents the other six from being attempted.
* Market-wide feeds are deduplicated (the sync service already does this) and
  are skipped when the caller marks them fresh, so adding one symbol does not
  burn the shared BrsApi daily quota on every activation.
* Failures are *reported*, never raised: the monitor is already saved by the
  time this runs, and an alert cannot be refused because a refresh failed.
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime
from typing import Any

from core.database import AsyncSession, text
from core.logging import get_logger
from services.alert_engine.settings import FreshnessPolicy

logger = get_logger(__name__)

#: Tables read by ``services.alert_engine.data.collect`` (+ market breadth).
SOURCE_TABLES = (
    "quote", "details", "history", "nav", "options", "index", "codal",
)

#: A per-source call may not hold a monitor-add request hostage. BrsApi's own
#: client has shorter timeouts; this is the outer deadline for the whole step.
SOURCE_TIMEOUT_SECONDS = 12.0

#: Whole-refresh budget. Seven sources × 12s could otherwise add over a minute
#: to a monitor-add request. Whatever is not reached is reported as skipped and
#: picked up by the periodic jobs, so freshness is never silently assumed.
REFRESH_BUDGET_SECONDS = 30.0


def _default_market_open() -> bool:
    """Use the execution-safe Tehran gate for provider refresh decisions."""
    from jobs.market_hours import tehran_market_open_for_decision

    return tehran_market_open_for_decision() is True


def _step(name: str, *, ok: bool, skipped: bool = False, detail: str = "", items: int = 0) -> dict[str, Any]:
    return {"source": name, "ok": ok, "skipped": skipped, "detail": detail, "items": items}


async def _run_step(name: str, call: Any, deadline: float) -> dict[str, Any]:
    """Run one sync with a deadline; a failure becomes a report, not an exception."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return _step(name, ok=False, skipped=True, detail="refresh time budget exhausted")
    try:
        report = await asyncio.wait_for(call(), timeout=min(remaining, SOURCE_TIMEOUT_SECONDS))
    except TimeoutError:
        logger.warning("alert-engine refresh: %s timed out", name)
        return _step(name, ok=False, detail="timeout")
    except Exception as exc:  # noqa: BLE001 — one dead feed must not block the other six
        logger.warning("alert-engine refresh: %s failed: %s", name, exc)
        return _step(name, ok=False, detail=f"{type(exc).__name__}: {exc}"[:200])
    items = int(getattr(report, "items_count", 0) or 0)
    if getattr(report, "skipped", False):
        return _step(name, ok=True, skipped=True, detail="recent sync exists", items=items)
    outcome = getattr(report, "outcome", "success")
    return _step(name, ok=bool(getattr(report, "success", False)),
                 detail=str(outcome or "")[:120], items=items)


async def _latest_fetched(session: AsyncSession, table: str, *, symbol: str | None = None) -> datetime | None:
    """Newest ``fetched_at`` in a market-wide BrsApi table (None when unreadable)."""
    try:
        where = " WHERE symbol=:symbol" if symbol is not None else ""
        row = (await session.execute(text(f"SELECT max(fetched_at) AS m FROM {table}{where}"),
                                     {"symbol":symbol} if where else {})).scalar_one_or_none()  # noqa: S608
    except Exception:  # noqa: BLE001 — unreadable freshness ⇒ refresh rather than trust
        return None
    if isinstance(row, datetime):
        return row.replace(tzinfo=UTC) if row.tzinfo is None else row
    return None


def _usable(stamp: datetime | None, *, now: datetime, market_open: bool, policy: FreshnessPolicy,
            open_key: str, closed_key: str) -> bool:
    """True when existing market-wide data is fresh enough to skip a refetch."""
    if stamp is None:
        return False
    age = (now - stamp).total_seconds()
    limit = getattr(policy, open_key) if market_open else getattr(policy, closed_key) * 3600
    return 0 <= age <= limit


async def refresh_symbol_tables(
    session: AsyncSession,
    symbol: str,
    *,
    category: str | None = None,
    monitor_id: str | None = None,
    now: datetime | None = None,
    market_open: bool | None = None,
    policy: FreshnessPolicy | None = None,
    client: Any = None,
) -> dict[str, Any]:
    """Refresh the seven tables the alert engine consumes, for one symbol.

    Returns ``{"symbol", "refreshed_at", "sources": {name: step_report}}``.
    Never raises. Market-wide feeds are only fetched when their stored copy is
    stale; symbol-scoped feeds are always retried because a newly added symbol
    commonly has none.
    """
    from brsapi.client import get_client
    from brsapi.config import BrsApiEndpoints
    from brsapi.models import CodalAnnouncementModel
    from brsapi.parsers import CodalParser
    from brsapi.services.sync_service import BrsApiSyncService

    now = now or datetime.now(UTC)
    policy = policy or FreshnessPolicy()
    if market_open is None:
        market_open = _default_market_open()
    svc = BrsApiSyncService(client=client or await get_client(), session=session)
    deadline = time.monotonic() + REFRESH_BUDGET_SECONDS
    sources: dict[str, Any] = {}

    # Per-symbol: always attempt (these are the feeds a new monitor lacks).
    # Never call sync_history_price here: it replaces an entire symbol series.
    from services.alert_engine.focus_refresh import refresh_for_monitor

    official = await refresh_for_monitor(session, monitor_id, symbol, now=now, market_open=market_open,
                                         seconds=max(0.0,deadline-time.monotonic()))
    sources["history"] = {"source":"history", **official.get("history",
        {"ok":False,"skipped":True,"detail":"verified official identity or refresh slot not available"})}
    sources["details"] = await _run_step("details", lambda: svc.sync_symbol_detail(session, symbol), deadline)
    if category and "fund" in category:
        sources["nav"] = await _run_step("nav", lambda: svc.sync_nav(session, symbol), deadline)
    else:
        sources["nav"] = _step("nav", ok=True, skipped=True, detail="not a fund")

    sources["codal"] = await _run_step("codal", lambda: svc.sync(
        endpoint=BrsApiEndpoints.CODAL_ANNOUNCEMENT,
        parser=CodalParser.parse_announcements_only,
        model_class=CodalAnnouncementModel,
        params={"l18": symbol, "page": "1"},
        session=session,
    ), deadline)

    # Market-wide: refetch only when the shared copy is stale. Everything in
    # this pass shares one quota; skipping a fresh feed is a real saving.
    quote_stamp = await _latest_fetched(session, "brsapi_symbol_snapshots", symbol=symbol)
    if official.get("quote",{}).get("ok"):
        sources["quote"] = {"source":"quote", **official["quote"]}
    elif _usable(quote_stamp, now=now, market_open=market_open, policy=policy,
               open_key="quote_open_seconds", closed_key="quote_closed_hours"):
        sources["quote"] = _step("quote", ok=True, skipped=True, detail="market snapshot is fresh")
    else:
        sources["quote"] = await _run_step("quote", lambda: svc.sync_all_symbols(session), deadline)

    option_stamp = await _latest_fetched(session, "brsapi_option_snapshots")
    if _usable(option_stamp, now=now, market_open=market_open, policy=policy,
               open_key="options_open_seconds", closed_key="options_closed_hours"):
        sources["options"] = _step("options", ok=True, skipped=True, detail="option snapshot is fresh")
    else:
        sources["options"] = await _run_step("options", lambda: svc.sync_options(session), deadline)

    index_stamp = await _latest_fetched(session, "brsapi_index_values")
    if _usable(index_stamp, now=now, market_open=market_open, policy=policy,
               open_key="index_open_seconds", closed_key="index_closed_hours"):
        sources["index"] = _step("index", ok=True, skipped=True, detail="index snapshot is fresh")
    else:
        sources["index"] = await _run_step("index", lambda: svc.sync_index(session), deadline)

    ok = sum(1 for s in sources.values() if s["ok"])
    return {
        "symbol": symbol,
        "refreshed_at": now.isoformat(),
        "sources": sources,
        "ok_sources": ok,
        "total_sources": len(sources),
    }
