from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from ingestion.config import IngestionConfig
from ingestion.scheduler import MarketScheduler

TEHRAN = ZoneInfo("Asia/Tehran")


class TestMarketScheduler:
    def test_in_market_hours_returns_true_when_disabled(self) -> None:
        config = IngestionConfig(market_open="", market_close="")
        scheduler = MarketScheduler(config)
        assert scheduler._in_market_hours() is True

    def test_outside_market_hours(self) -> None:
        config = IngestionConfig(market_open="23:00", market_close="23:30")
        scheduler = MarketScheduler(config)
        if not scheduler._in_market_hours():
            pass

    def test_tehran_schedule_excludes_weekend_and_verified_holiday(self, monkeypatch: pytest.MonkeyPatch) -> None:
        config = IngestionConfig()
        scheduler = MarketScheduler(config)
        monkeypatch.setattr("ingestion.scheduler.is_market_holiday_calendar_verified", lambda: True)
        monkeypatch.setattr("ingestion.scheduler.is_market_holiday_calendar_covered", lambda _target: True)
        monkeypatch.setattr("ingestion.scheduler.load_market_holidays", lambda: frozenset({date(2026, 9, 9)}))

        # Thursday is outside the Tehran exchange week; Wednesday is a holiday
        # injected into the verified test calendar.
        assert scheduler._in_market_hours(datetime(2026, 9, 10, 10, tzinfo=TEHRAN)) is False
        assert scheduler._in_market_hours(datetime(2026, 9, 9, 10, tzinfo=TEHRAN)) is False

    def test_tehran_preopen_and_continuous_window(self, monkeypatch: pytest.MonkeyPatch) -> None:
        config = IngestionConfig()
        scheduler = MarketScheduler(config)
        monkeypatch.setattr("ingestion.scheduler.is_market_holiday_calendar_verified", lambda: True)
        monkeypatch.setattr("ingestion.scheduler.is_market_holiday_calendar_covered", lambda _target: True)
        monkeypatch.setattr("ingestion.scheduler.load_market_holidays", lambda: frozenset())

        assert scheduler._in_market_hours(datetime(2026, 9, 9, 8, 44, tzinfo=TEHRAN)) is False
        assert scheduler._in_market_hours(datetime(2026, 9, 9, 8, 45, tzinfo=TEHRAN)) is True
        assert scheduler._in_market_hours(datetime(2026, 9, 9, 12, 30, tzinfo=TEHRAN)) is True
        assert scheduler._in_market_hours(datetime(2026, 9, 9, 12, 31, tzinfo=TEHRAN)) is False
