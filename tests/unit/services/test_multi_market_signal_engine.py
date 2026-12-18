"""Unit tests for MultiMarketSignalEngine's MarketSignal.to_standard().

Tests the 7-field standard signal schema (symbol, side, entry_price,
stop_loss, take_profit, confidence, timestamp) and its Persian
price-string parsing — pure functions, no DB / async I/O.
"""

from __future__ import annotations

from collections import namedtuple
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from brsapi.fund_nav_schedule import FundNavSession
from brsapi.models.commodity import GoldCoinPriceModel
from services.intraday_candles import resample_intraday_bars
from services.multi_market_signal_engine import (
    MarketSignal,
    MultiMarketSignalEngine,
    _extract_price,
    _latest_per_key_select,
)


def _signal(**overrides):
    kwargs = {
        "symbol": "فولاد",
        "name": "فولاد مبارکه",
        "market": "stock",
        "direction": "buy",
        "timeframe": "daily",
        "entry_zone": "محدوده ورود: ۹۸۰,۰۰۰ تا ۱,۰۰۰,۰۰۰ ریال",
        "stop_loss": "۹۷۵,۰۰۰ ریال (کاهش ۵.۰٪)",
        "targets": "هدف اول: ۱,۰۵۰,۰۰۰ | هدف دوم: ۱,۱۰۰,۰۰۰",
        "risk_reward": "۱ به ۲",
        "price": 1_000_000.0,
        "change_pct": 2.5,
        "score": 75.0,
        "strength": 0.65,
        "confidence": 0.72,
        "source": "smart_money_technical",
        "created_at": "2024-01-01T00:00:00",
        "execution_status": "tradable",
        **overrides,
    }
    return MarketSignal(**kwargs)


class TestMarketSignalToStandard:
    """Test MarketSignal.to_standard() output schema."""

    def test_contains_exactly_7_standard_fields(self):
        sig = _signal()
        std = sig.to_standard()
        assert set(std.keys()) == {
            "symbol", "side", "entry_price", "stop_loss",
            "take_profit", "confidence", "timestamp",
        }

    def test_standard_field_values(self):
        sig = _signal()
        std = sig.to_standard()
        assert std["symbol"] == "فولاد"
        assert std["side"] == "buy"
        assert std["entry_price"] == 1_000_000.0      # uses numeric price
        assert std["stop_loss"] == 975_000.0          # parsed from Persian string
        assert std["take_profit"] == 1_050_000.0      # first target parsed
        assert std["confidence"] == 0.72
        assert std["timestamp"] == "2024-01-01T00:00:00"

    def test_entry_price_falls_back_to_entry_zone_when_price_zero(self):
        sig = _signal(price=0.0)
        std = sig.to_standard()
        assert std["entry_price"] == 980_000.0  # first number in entry_zone

    def test_side_maps_sell_direction(self):
        std = _signal(direction="sell").to_standard()
        assert std["side"] == "sell"

    def test_unparseable_stop_loss_returns_none(self):
        sig = _signal(stop_loss="پریمیوم صفر (از دست دادن کل پریمیوم)")
        assert sig.to_standard()["stop_loss"] is None

    def test_confidence_rounded_to_4_decimals(self):
        std = _signal(confidence=0.72654321).to_standard()
        assert std["confidence"] == 0.7265

    def test_timestamp_falls_back_to_now_when_empty(self):
        sig = _signal(created_at="")
        ts = sig.to_standard()["timestamp"]
        assert ts  # non-empty ISO timestamp

    def test_stock_signal_is_computed_for_every_supported_timeframe(self):
        engine = MultiMarketSignalEngine()
        closes = [100.0 + i * 0.5 for i in range(80)]
        highs = [price + 1.0 for price in closes]
        lows = [price - 1.0 for price in closes]
        volumes = [10_000.0 + i * 50 for i in range(80)]

        generated = {
            engine.TIMEFRAMES[tf]: engine._compute_stock_signal(
                "فولاد", "فولاد مبارکه", closes[-1], 1.0, volumes[-1], 1_000_000,
                closes, volumes, highs, lows, tf, days,
            )
            for tf, days in engine.TIMEFRAMES.items()
        }

        assert set(generated) == set(engine.TIMEFRAMES.values())
        assert all(signal is not None for signal in generated.values())

    def test_intraday_signal_uses_confirmed_resampled_bars(self):
        engine = MultiMarketSignalEngine()
        start = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
        rows = [
            {
                "timestamp": start + timedelta(minutes=2 * index),
                "open": 100.0 + index,
                "high": 101.0 + index,
                "low": 99.0 + index,
                "close": 100.5 + index,
                "volume": 10_000 + index,
            }
            for index in range(60)
        ]
        bars = resample_intraday_bars(rows, interval_minutes=5)
        signal = engine._compute_stock_signal(
            "فولاد", "فولاد مبارکه", bars[-1].close, 1.0, bars[-1].volume,
            1_000_000, [bar.close for bar in bars], [bar.volume for bar in bars],
            [bar.high for bar in bars], [bar.low for bar in bars], "5m", 3,
        )

        assert signal is not None
        assert len(bars) >= 14
        assert bars[-1].confirmed_at > bars[-1].timestamp
        signal.bar_confirmed = True
        signal.bar_close_at = bars[-1].confirmed_at.isoformat()
        payload = signal.to_dict()
        assert payload["confirmation_status"] == "confirmed"
        assert payload["bar_confirmed"] is True

    def test_intraday_timeframes_are_backed_by_two_minute_feed(self):
        assert MultiMarketSignalEngine.INTRADAY_TIMEFRAMES == {"5m": 5, "15m": 15}

    @pytest.mark.asyncio
    async def test_intraday_loader_marks_only_confirmed_bars(self):
        engine = MultiMarketSignalEngine()
        tehran = ZoneInfo("Asia/Tehran")
        today = datetime.now(tehran).date()
        CandleRow = namedtuple(
            "CandleRow", "symbol gregorian_date time open high low close volume",
        )
        rows = [
            CandleRow(
                "فولاد", today, (datetime(2026, 12, 6, 9, 0) + timedelta(minutes=2 * index)).strftime("%H:%M:%S"),
                100.0 + index, 101.0 + index, 99.0 + index,
                100.5 + index, 10_000 + index,
            )
            for index in range(60)
        ]

        class FakeResult:
            def fetchall(self):
                return rows

        class FakeSession:
            async def execute(self, _statement):
                return FakeResult()

        stock = ("فولاد", "فولاد مبارکه", 160.0, 159.0, None, None, None, None,
                 10_059, 1_000_000, None, 1.0)
        signals = await engine._signals_stocks_intraday(FakeSession(), [stock])

        assert signals
        assert {signal.timeframe for signal in signals} == {"5m"}
        assert all(signal.bar_confirmed for signal in signals)
        assert all(signal.bar_close_at and "+03:30" in signal.bar_close_at for signal in signals)
        assert all(signal.source == "intraday_candlestick_analysis" for signal in signals)


class TestMarketSignalLifecycle:
    def test_to_dict_rejects_flag_without_auditable_close_time(self):
        payload = _signal(
            bar_confirmed=True,
            bar_close_at=None,
        ).to_dict()

        assert payload["confirmation_status"] == "pending"
        assert payload["is_actionable"] is False

    def test_to_dict_accepts_timezone_aware_close_time(self):
        payload = _signal(
            bar_confirmed=True,
            bar_close_at="2026-12-04T12:30:00+03:30",
        ).to_dict()

        assert payload["confirmation_status"] == "confirmed"
        assert payload["is_actionable"] is True


class TestLatestMarketRows:
    def test_latest_per_key_query_partitions_by_symbol_and_keeps_one_row(self):
        statement = _latest_per_key_select(
            columns=(
                GoldCoinPriceModel.symbol,
                GoldCoinPriceModel.price,
                GoldCoinPriceModel.time_unix,
            ),
            key_column=GoldCoinPriceModel.symbol,
            order_columns=(
                GoldCoinPriceModel.time_unix.desc().nulls_last(),
                GoldCoinPriceModel.id.desc(),
            ),
            predicate=GoldCoinPriceModel.price > 0,
        )

        sql = str(statement.compile(compile_kwargs={"literal_binds": True}))
        assert "PARTITION BY brsapi_gold_coin_prices.symbol" in sql
        assert "WHERE anon_1._rn <= 1" in sql
        assert "brsapi_gold_coin_prices.price > 0" in sql


class TestStockExecutionContext:
    def test_order_book_and_symbol_state_are_attached_to_directional_signals(self):
        stocks = [
            ("فولاد", "فولاد مبارکه", 100.0, 99.0, None, None, None, None,
             1_000, 100_000, None, 1.0, None, None, None, None,
             100.0, 5_000, None, 0),
            ("شستا", "سرمایه‌گذاری تأمین اجتماعی", 100.0, 99.0, None, None, None, None,
             1_000, 100_000, None, 1.0, None, None, None, None,
             100.0, 5_000, 101.0, 5_000),
        ]
        signals = [
            _signal(symbol="فولاد", direction="buy"),
            _signal(symbol="شستا", direction="buy"),
        ]

        MultiMarketSignalEngine._attach_execution_status(
            signals,
            stocks,
            {"فولاد": "مجاز", "شستا": "مجاز"},
        )

        assert signals[0].execution_status == "locked_buy_queue"
        assert signals[1].execution_status == "tradable"

    def test_stock_universe_uses_fund_session_for_fund_sector(self):
        signals = [
            _signal(symbol="اهرَم"),
            _signal(symbol="فولاد"),
        ]

        MultiMarketSignalEngine._attach_session_profiles(
            signals,
            {
                "اهرَم": "صندوق‌های سرمایه‌گذاری قابل معامله",
                "فولاد": "فلزات اساسی",
            },
        )

        assert signals[0].market == "stock"
        assert signals[0].session_profile == "fund"
        assert signals[1].session_profile == "tse_equity"

    def test_explicit_fund_session_overrides_stock_universe_label(self):
        """A type-1/stock universe row may still be a fixed-income fund."""
        signals = [_signal(symbol="ثابت-سهامی")]

        MultiMarketSignalEngine._attach_session_profiles(
            signals,
            {"ثابت-سهامی": "سهامی"},
            fund_sessions={"ثابت-سهامی": FundNavSession(time(12, 30), time(18, 0))},
        )

        assert signals[0].session_profile == "fund"

    def test_registered_fund_type_overrides_stock_sector_label(self):
        signals = [_signal(symbol="درآمد-ثابت")]

        MultiMarketSignalEngine._attach_session_profiles(
            signals,
            {"درآمد-ثابت": "سهامی"},
            fund_type_by_symbol={"درآمد-ثابت": "درآمد ثابت"},
        )

        assert signals[0].session_profile == "fund"


class TestExtractPrice:
    """Test the _extract_price helper used by to_standard()."""

    def test_plain_number(self):
        assert _extract_price("95") == 95.0

    def test_persian_digits_with_thousands_separator(self):
        assert _extract_price("۹۷۵,۰۰۰ ریال") == 975_000.0

    def test_latin_digits_with_thousands_separator(self):
        assert _extract_price("1,050,000 ریال") == 1_050_000.0

    def test_decimal_prices(self):
        assert _extract_price("$1,234.56") == 1234.56

    def test_negative_number(self):
        assert _extract_price("-3.5%") == -3.5

    def test_million_suffix_from_fmt_price(self):
        # _fmt_price emits "1.1M" for prices >= 1M — must expand, not return 1.1
        assert _extract_price("1.1M ریال") == 1_100_000.0

    def test_thousand_suffix(self):
        assert _extract_price("2.5K") == 2_500.0

    def test_first_number_wins(self):
        assert _extract_price("هدف اول: ۱۰۵ | هدف دوم: ۱۱۰") == 105.0

    def test_million_suffix_in_targets(self):
        sig = _signal(targets="هدف اول: 1.1M | هدف دوم: 1.2M")
        assert sig.to_standard()["take_profit"] == 1_100_000.0

    def test_no_number_returns_none(self):
        assert _extract_price("پریمیوم صفر") is None

    def test_empty_string_returns_none(self):
        assert _extract_price("") is None
        assert _extract_price(None) is None
