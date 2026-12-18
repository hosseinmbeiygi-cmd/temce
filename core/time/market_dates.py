"""Explicit Jalali/Gregorian provenance for Tehran market dates."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class MarketDate:
    gregorian_date: date
    shamsi_date: str


def parse_market_date(raw: str | None) -> MarketDate | None:
    """Parse a Jalali or Gregorian market date without guessing formats."""
    if not raw:
        return None
    value = str(raw).strip().replace("/", "-")
    if len(value) == 8 and value.isdigit():
        value = f"{value[:4]}-{value[4:6]}-{value[6:]}"
    parts = value.split("-")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        return None
    year, month, day = (int(part) for part in parts)
    try:
        if 1300 <= year <= 1600:
            import jdatetime

            jalali = jdatetime.date(year, month, day)
            return MarketDate(
                gregorian_date=jalali.togregorian(),
                shamsi_date=jalali.strftime("%Y-%m-%d"),
            )
        if 1900 <= year <= 2200:
            gregorian = date(year, month, day)
            import jdatetime

            jalali = jdatetime.date.fromgregorian(date=gregorian)
            return MarketDate(
                gregorian_date=gregorian,
                shamsi_date=jalali.strftime("%Y-%m-%d"),
            )
    except (TypeError, ValueError, OverflowError):
        return None
    return None
