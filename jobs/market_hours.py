"""
Tehran stock-market trading-hours helper.

BrsApi.ir free tier has a limited daily quota. Running the frequent
TSETMC/IME sync jobs around the clock burns the whole quota at night
(market closed), so by morning the API answers HTTP 402 "payment_required"
and the data never updates. These jobs should only run inside Tehran
trading hours (Sat–Wed 08:45–12:30).
"""

from __future__ import annotations

import json
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from core.logging import get_logger

logger = get_logger(__name__)

_TEHRAN_TZ = "Asia/Tehran"
_DEFAULT_HOLIDAY_PATH = Path(__file__).resolve().parents[1] / "market_holidays.json"
MARKET_OPEN_HOUR = 8
MARKET_OPEN_MINUTE = 45
CONTINUOUS_OPEN_HOUR = 9
CONTINUOUS_OPEN_MINUTE = 0
MARKET_CLOSE_HOUR = 12
MARKET_CLOSE_MINUTE = 30
# Tehran weekend: Thursday + Friday
_WEEKEND_DAYS = {3, 4}  # Python weekday(): Mon=0 … Thu=3, Fri=4

# Codal announcements are published after filings, including Thursday (the
# Tehran weekend). The Codal jobs use their own window instead of the market
# window; the night is skipped to save the BrsApi daily quota.
CODAL_OPEN_HOUR = 8
CODAL_OPEN_MINUTE = 0
CODAL_CLOSE_HOUR = 20
CODAL_CLOSE_MINUTE = 0


def _parse_calendar_date(value: Any) -> date:
    if not isinstance(value, str):
        raise ValueError("market date must be an ISO date string")
    parts = value.strip().split("-")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise ValueError(f"invalid market date: {value}")
    year, month, day = (int(part) for part in parts)
    if 1300 <= year <= 1600:
        import jdatetime

        return jdatetime.date(year, month, day).togregorian()
    return date(year, month, day)


@lru_cache(maxsize=4)
def load_market_holidays(path: str | Path | None = None) -> frozenset[date]:
    """Load Gregorian and Jalali ISO holiday dates for the Tehran exchange."""
    holiday_path = (
        Path(path)
        if path is not None
        else _DEFAULT_HOLIDAY_PATH
    )
    if not holiday_path.exists():
        return frozenset()
    payload: Any = json.loads(holiday_path.read_text(encoding="utf-8"))
    values = payload.get("holidays", []) if isinstance(payload, dict) else payload
    if not isinstance(values, list):
        raise ValueError("market_holidays.json must contain a list or {holidays: []}")
    parsed: set[date] = set()
    for value in values:
        parsed.add(_parse_calendar_date(value))
    return frozenset(parsed)


@lru_cache(maxsize=4)
def is_market_holiday_calendar_verified(path: str | Path | None = None) -> bool:
    """Return whether a holiday file carries explicit authoritative provenance.

    A plain list is intentionally accepted by ``load_market_holidays`` for
    injected test calendars and backward compatibility, but it is not enough
    to release a production decision gate. The repository calendar is expected
    to carry sourced, versioned provenance and an explicit coverage range;
    injected or incomplete files therefore remain unverified.
    """
    holiday_path = Path(path) if path is not None else _DEFAULT_HOLIDAY_PATH
    try:
        payload = json.loads(holiday_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    if not isinstance(payload, dict) or payload.get("verified") is not True:
        return False
    source = payload.get("source")
    version = payload.get("version")
    coverage = payload.get("coverage")
    return bool(source and version and isinstance(coverage, dict) and coverage.get("from") and coverage.get("to"))


@lru_cache(maxsize=4)
def is_market_holiday_calendar_covered(target: date, path: str | Path | None = None) -> bool:
    """Return whether the verified calendar explicitly covers ``target``."""
    holiday_path = Path(path) if path is not None else _DEFAULT_HOLIDAY_PATH
    if not is_market_holiday_calendar_verified(holiday_path):
        return False
    try:
        payload = json.loads(holiday_path.read_text(encoding="utf-8"))
        coverage = payload["coverage"]
        start = _parse_calendar_date(coverage["from"])
        end = _parse_calendar_date(coverage["to"])
        return start <= target <= end
    except (KeyError, OSError, TypeError, ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return False


def _now_tehran() -> datetime:
    """Return the current wall-clock time in Tehran (fail-open on errors)."""
    import pytz

    return datetime.now(pytz.timezone(_TEHRAN_TZ))


def _in_window(
    now: datetime,
    open_hour: int,
    open_minute: int,
    close_hour: int,
    close_minute: int,
    holidays: set[date] | frozenset[date] | None = None,
) -> bool:
    """True when ``now`` (Tehran wall-clock) falls inside the window on a workday."""
    if now.weekday() in _WEEKEND_DAYS or (holidays and now.date() in holidays):
        return False
    open_dt = now.replace(hour=open_hour, minute=open_minute, second=0, microsecond=0)
    close_dt = now.replace(hour=close_hour, minute=close_minute, second=0, microsecond=0)
    return open_dt <= now <= close_dt


def is_tehran_market_open() -> bool:
    """True when Tehran stock market is inside trading hours.

    Trading hours: Saturday–Wednesday 08:45–12:30 (Asia/Tehran).
    Thursday & Friday (Iranian weekend) are always closed.

    On timezone/lookup errors it returns True (fail-open) so a tz
    problem never blocks data synchronisation.
    """
    try:
        return _in_window(
            _now_tehran(),
            MARKET_OPEN_HOUR,
            MARKET_OPEN_MINUTE,
            MARKET_CLOSE_HOUR,
            MARKET_CLOSE_MINUTE,
            load_market_holidays(),
        )
    except Exception:  # noqa: BLE001 — never block sync on tz errors
        logger.warning("Market-hours check failed; allowing sync", exc_info=True)
        return True


def tehran_market_open_for_decision(
    now: datetime | None = None,
    holidays: set[date] | None = None,
) -> bool | None:
    """Fail-closed Tehran stock status for signal execution decisions.

    This is intentionally separate from :func:`is_tehran_market_open`, whose
    ingestion contract is fail-open to preserve data synchronization. Decision
    gates must never release a signal when the clock is unavailable.
    """
    try:
        current = now or _now_tehran()
        if holidays is None:
            if not is_market_holiday_calendar_verified():
                logger.warning("Tehran holiday calendar is missing or unverified; blocking decision gate")
                return None
            if not is_market_holiday_calendar_covered(current.date()):
                logger.warning("Tehran holiday calendar does not cover the decision date; blocking decision gate")
                return None
            holiday_set = load_market_holidays()
        else:
            holiday_set = holidays
        # 08:45–09:00 is the order-collection auction.  It is a valid
        # ingestion window, but not a continuous execution window; signal and
        # alert decisions must remain suspended until continuous trading.
        return _in_window(
            current,
            CONTINUOUS_OPEN_HOUR,
            CONTINUOUS_OPEN_MINUTE,
            MARKET_CLOSE_HOUR,
            MARKET_CLOSE_MINUTE,
            holiday_set,
        )
    except Exception:  # noqa: BLE001 — unknown execution status must block
        logger.warning("Decision market-hours check failed; blocking execution")
        return None


def tehran_market_open_for_sync() -> bool:
    """Fail-closed gate for market-sensitive synchronization jobs.

    ``is_tehran_market_open`` is retained for backward compatibility with
    non-critical ingestion callers that historically fail open.  Synchronizers
    may run during the 08:45 order-collection window, while decision and alert
    paths use :func:`tehran_market_open_for_decision` and wait for 09:00.
    An unknown calendar or clock is never treated as open.
    """
    try:
        current = _now_tehran()
        if not is_market_holiday_calendar_verified():
            logger.warning("Tehran holiday calendar is missing or unverified; blocking sync gate")
            return False
        if not is_market_holiday_calendar_covered(current.date()):
            logger.warning("Tehran holiday calendar does not cover the sync date; blocking sync gate")
            return False
        return _in_window(
            current,
            MARKET_OPEN_HOUR,
            MARKET_OPEN_MINUTE,
            MARKET_CLOSE_HOUR,
            MARKET_CLOSE_MINUTE,
            load_market_holidays(),
        )
    except Exception:  # noqa: BLE001 — unknown sync status must block
        logger.warning("Sync market-hours check failed; blocking sync", exc_info=True)
        return False


def is_tehran_codal_window() -> bool:
    """True inside the Codal publishing window (every day 08:00–20:00 Tehran).

    Codal does not follow the exchange calendar: announcements are filed on
    Thursday (the Tehran weekend) too — the v2 feed returns them with the
    current Jalali date. Only the night is skipped, to preserve the BrsApi
    daily quota.
    """
    try:
        now = _now_tehran()
        open_dt = now.replace(hour=CODAL_OPEN_HOUR, minute=CODAL_OPEN_MINUTE, second=0, microsecond=0)
        close_dt = now.replace(hour=CODAL_CLOSE_HOUR, minute=CODAL_CLOSE_MINUTE, second=0, microsecond=0)
        return open_dt <= now <= close_dt
    except Exception:  # noqa: BLE001 — never block sync on tz errors
        logger.warning("Codal-hours check failed; allowing sync", exc_info=True)
        return True
