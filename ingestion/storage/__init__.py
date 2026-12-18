from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from core.logging import get_logger

logger = get_logger(__name__)


class DataQualityError(ValueError):
    """Raised when an event fails the storage boundary's quality contract."""


def _number(data: dict[str, Any], key: str) -> Decimal | None:
    value = data.get(key)
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value).replace(",", ""))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise DataQualityError(f"invalid_number:{key}") from exc
    if not number.is_finite():
        raise DataQualityError(f"invalid_number:{key}")
    return number


def _non_negative(data: dict[str, Any], *keys: str) -> None:
    for key in keys:
        value = _number(data, key)
        if value is not None and value < 0:
            raise DataQualityError(f"negative_{key}")


def _validate_trade_date(data: dict[str, Any]) -> None:
    value = data.get("trade_date")
    if value is None or value == "":
        raise DataQualityError("missing_trade_date")
    try:
        date_number = int(value)
    except (TypeError, ValueError) as exc:
        raise DataQualityError("invalid_trade_date") from exc
    if date_number < 19000101 or date_number > 21001231:
        raise DataQualityError("invalid_trade_date")


def _validate_trade_tick(data: dict[str, Any]) -> None:
    _validate_trade_date(data)
    price = _number(data, "price")
    if price is None:
        raise DataQualityError("missing_price")
    if price < 0:
        raise DataQualityError("non_positive_price")
    _non_negative(data, "volume", "value", "trade_count")


def _validate_market_snapshot(data: dict[str, Any]) -> None:
    prices = [_number(data, key) for key in ("last_price", "close_price", "first_price", "high_price", "low_price")]
    if all(value is None for value in prices):
        raise DataQualityError("missing_price")
    if any(value is not None and value < 0 for value in prices):
        raise DataQualityError("non_positive_price")
    high = _number(data, "high_price")
    low = _number(data, "low_price")
    if high is not None and low is not None and high > 0 and low > 0 and high < low:
        raise DataQualityError("ohlc_order")
    _non_negative(data, "volume", "value", "trade_count", "base_volume")


def _validate_orderbook_level(data: dict[str, Any]) -> None:
    if str(data.get("side") or "").lower() not in {"bid", "ask"}:
        raise DataQualityError("invalid_side")
    price = _number(data, "price")
    if price is None or price <= 0:
        raise DataQualityError("non_positive_price")
    _non_negative(data, "volume", "order_count", "rank")


def _validate_daily_ohlcv(data: dict[str, Any]) -> None:
    _validate_trade_date(data)
    values = {
        "open": _first_not_none(data, "first_price", "open"),
        "high": _first_not_none(data, "high_price", "high"),
        "low": _first_not_none(data, "low_price", "low"),
        "close": _first_not_none(data, "close_price", "close"),
    }
    parsed = {key: _number(values, key) for key in values}
    if parsed["close"] is None:
        raise DataQualityError("missing_close")
    if any(value is not None and value < 0 for value in parsed.values()):
        raise DataQualityError("non_positive_price")
    positive = {key: value for key, value in parsed.items() if value is not None and value > 0}
    if len(positive) == 4:
        high = positive["high"]
        low = positive["low"]
        if high < low or high < max(positive["open"], positive["close"]) or low > min(positive["open"], positive["close"]):
            raise DataQualityError("ohlc_order")
    _non_negative(data, "volume", "value", "trade_count")


def _first_not_none(data: dict[str, Any], primary: str, fallback: str) -> Any:
    """Return *primary* unless it is missing/None; 0 is a valid value."""
    value = data.get(primary)
    return value if value is not None else data.get(fallback)


class StorageLayer:
    def __init__(self, db: Any) -> None:
        self._db = db

    async def write_trade_tick(self, instrument_id: str, data: dict[str, Any]) -> None:
        _validate_trade_tick(data)
        await self._db.execute(
            """
            INSERT INTO trade_ticks (instrument_id, trade_date, price, volume, value, trade_count, fetched_at)
            VALUES ($1, $2, $3, $4, $5, $6, NOW())
            ON CONFLICT DO NOTHING
            """,
            instrument_id,
            data.get("trade_date"),
            data.get("price"),
            data.get("volume", 0),
            data.get("value"),
            data.get("trade_count", 0),
        )

    async def write_market_snapshot(self, instrument_id: str, data: dict[str, Any]) -> None:
        _validate_market_snapshot(data)
        await self._db.execute(
            """
            INSERT INTO ingestion_market_snapshots (
                instrument_id, last_price, close_price, first_price,
                high_price, low_price, volume, value, trade_count,
                yesterday_close, eps, base_volume, fetched_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, NOW())
            """,
            instrument_id,
            data.get("last_price"),
            data.get("close_price"),
            data.get("first_price"),
            data.get("high_price"),
            data.get("low_price"),
            data.get("volume", 0),
            data.get("value"),
            data.get("trade_count", 0),
            data.get("yesterday_close"),
            data.get("eps"),
            data.get("base_volume", 0),
        )

    async def write_orderbook_level(self, instrument_id: str, data: dict[str, Any]) -> None:
        _validate_orderbook_level(data)
        await self._db.execute(
            """
            INSERT INTO orderbook_events (
                instrument_id, side, price, volume, order_count, rank, fetched_at
            ) VALUES ($1, $2, $3, $4, $5, $6, NOW())
            """,
            instrument_id,
            data.get("side"),
            data.get("price"),
            data.get("volume", 0),
            data.get("order_count", 0),
            data.get("rank", 0),
        )

    async def write_daily_ohlcv(self, instrument_id: str, data: dict[str, Any]) -> None:
        _validate_daily_ohlcv(data)
        await self._db.execute(
            """
            INSERT INTO daily_ohlcv (
                instrument_id, trade_date, open, high, low, close,
                volume, value, trade_count, fetched_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, NOW())
            ON CONFLICT (instrument_id, trade_date) DO UPDATE SET
                open = EXCLUDED.open,
                high = EXCLUDED.high,
                low = EXCLUDED.low,
                close = EXCLUDED.close,
                volume = EXCLUDED.volume,
                value = EXCLUDED.value,
                trade_count = EXCLUDED.trade_count
            """,
            instrument_id,
            data.get("trade_date"),
            _first_not_none(data, "first_price", "open"),
            _first_not_none(data, "high_price", "high"),
            _first_not_none(data, "low_price", "low"),
            _first_not_none(data, "close_price", "close"),
            data.get("volume", 0),
            data.get("value"),
            data.get("trade_count", 0),
        )
