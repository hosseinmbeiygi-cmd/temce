"""Safe scheduling rules for BrsApi ETF NAV requests.

The NAV endpoint is symbol-scoped and is only meaningful for funds.  Fund
trading sessions are not uniform: the common session is 09:00–12:30, while
some funds publish/trade in an afternoon session.  This module keeps that
decision pure and configuration-driven so the scheduler never turns an
unknown schedule into an outbound request.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, time
from typing import Any

from jobs.market_hours import (
    is_market_holiday_calendar_covered,
    is_market_holiday_calendar_verified,
    load_market_holidays,
)

_WEEKEND_DAYS = {3, 4}  # Thursday and Friday in the Tehran trading calendar.


@dataclass(frozen=True)
class FundNavSession:
    """One inclusive Tehran wall-clock session for a fund's NAV feed."""

    open_time: time
    close_time: time

    def contains(self, current: time) -> bool:
        return self.open_time <= current <= self.close_time


DEFAULT_FUND_NAV_SESSION = FundNavSession(time(9, 0), time(12, 30))


def _parse_clock(value: Any, *, field: str) -> time:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be HH:MM or HH:MM:SS")
    try:
        parts = [int(part) for part in value.strip().split(":")]
        if len(parts) == 2:
            return time(parts[0], parts[1])
        if len(parts) == 3:
            return time(parts[0], parts[1], parts[2])
    except (TypeError, ValueError):
        pass
    raise ValueError(f"{field} must be a valid Tehran clock time")


def _session_from_value(value: Any, *, symbol: str) -> FundNavSession:
    if isinstance(value, Mapping):
        opened = value.get("open", value.get("open_time", value.get("nav_open_time")))
        closed = value.get("close", value.get("close_time", value.get("nav_close_time")))
    elif isinstance(value, (list, tuple)) and len(value) == 2:
        opened, closed = value
    else:
        raise ValueError(f"schedule for {symbol} must contain open and close")
    session = FundNavSession(
        _parse_clock(opened, field=f"{symbol}.open"),
        _parse_clock(closed, field=f"{symbol}.close"),
    )
    if session.open_time >= session.close_time:
        raise ValueError(f"schedule for {symbol} must not cross midnight")
    return session


def load_fund_nav_sessions(raw: str | None = None) -> dict[str, FundNavSession]:
    """Load optional per-symbol sessions from ``BRSAPI_FUND_NAV_SESSIONS``.

    Example::

        {"صندوق_دیر":{"open":"12:30","close":"18:00"}}

    An absent/blank setting means no overrides.  Invalid configuration is a
    hard error so the caller can fail closed instead of silently polling at
    an unsafe time.
    """

    payload = raw if raw is not None else os.getenv("BRSAPI_FUND_NAV_SESSIONS", "")
    if not payload.strip():
        return {}
    try:
        decoded = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise ValueError("BRSAPI_FUND_NAV_SESSIONS must be valid JSON") from exc
    if not isinstance(decoded, dict):
        raise ValueError("BRSAPI_FUND_NAV_SESSIONS must be a JSON object")
    return {
        str(symbol).strip(): _session_from_value(value, symbol=str(symbol).strip())
        for symbol, value in decoded.items()
        if str(symbol).strip()
    }


def fund_nav_session_for(
    symbol: str,
    *,
    sessions: Mapping[str, FundNavSession] | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> FundNavSession:
    """Resolve a symbol's session without guessing an afternoon window.

    Explicit scheduler configuration wins, then optional provider metadata,
    and finally the conservative regular-session default.
    """

    if sessions and symbol in sessions:
        return sessions[symbol]
    if metadata and metadata.get("nav_open_time") and metadata.get("nav_close_time"):
        return _session_from_value(metadata, symbol=symbol)
    return DEFAULT_FUND_NAV_SESSION


def is_fund_nav_open(
    now: datetime,
    *,
    symbol: str | None = None,
    sessions: Mapping[str, FundNavSession] | None = None,
    metadata: Mapping[str, Any] | None = None,
    holidays: set | frozenset | None = None,
) -> bool:
    """Return whether a fund NAV request is allowed at Tehran local time."""

    if now.weekday() in _WEEKEND_DAYS:
        return False
    if holidays is None:
        if not is_market_holiday_calendar_verified() or not is_market_holiday_calendar_covered(now.date()):
            return False
        holiday_set = load_market_holidays()
    else:
        holiday_set = holidays
    if now.date() in holiday_set:
        return False
    session = fund_nav_session_for(symbol or "", sessions=sessions, metadata=metadata)
    return session.contains(now.time())


def is_tehran_market_day(
    now: datetime,
    *,
    holidays: set | frozenset | None = None,
) -> bool:
    """Return whether an end-of-day NAV sweep may run today."""

    if now.weekday() in _WEEKEND_DAYS:
        return False
    if holidays is None:
        if not is_market_holiday_calendar_verified() or not is_market_holiday_calendar_covered(now.date()):
            return False
        holidays = load_market_holidays()
    return now.date() not in holidays


def open_fund_symbols(
    symbols: list[str],
    now: datetime,
    *,
    sessions: Mapping[str, FundNavSession] | None = None,
    metadata_by_symbol: Mapping[str, Mapping[str, Any]] | None = None,
    holidays: set | frozenset | None = None,
) -> list[str]:
    """Return unique symbols whose own configured NAV session is open."""

    result: list[str] = []
    seen: set[str] = set()
    for raw_symbol in symbols:
        symbol = str(raw_symbol).strip()
        if not symbol or symbol in seen:
            continue
        if is_fund_nav_open(
            now,
            symbol=symbol,
            sessions=sessions,
            metadata=(metadata_by_symbol or {}).get(symbol),
            holidays=holidays,
        ):
            result.append(symbol)
            seen.add(symbol)
    return result
