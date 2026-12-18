"""Data-quality gates for the ingestion storage boundary."""

from __future__ import annotations

import pytest

from ingestion.storage import DataQualityError, StorageLayer


class FakeDB:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...]]] = []

    async def execute(self, query: str, *params: object) -> str:
        self.calls.append((query, params))
        return "INSERT 0 1"


@pytest.mark.parametrize(
    ("method", "data", "reason"),
    [
        ("write_daily_ohlcv", {"trade_date": 20261203, "open": 100, "high": 90, "low": 80, "close": 85}, "ohlc_order"),
        ("write_daily_ohlcv", {"trade_date": 20261203, "open": 100, "high": 110, "low": 95, "close": None}, "missing_close"),
        ("write_daily_ohlcv", {"trade_date": 20261203, "open": -1, "high": 2, "low": 1, "close": 2}, "non_positive_price"),
        ("write_trade_tick", {"trade_date": 20261203, "price": None}, "missing_price"),
        ("write_market_snapshot", {"last_price": -1, "close_price": None}, "non_positive_price"),
        ("write_orderbook_level", {"side": "middle", "price": 100, "volume": 1, "rank": 1}, "invalid_side"),
        ("write_orderbook_level", {"side": "bid", "price": 100, "volume": -1, "rank": 1}, "negative_volume"),
    ],
)
async def test_storage_rejects_invalid_market_data(method: str, data: dict[str, object], reason: str) -> None:
    db = FakeDB()

    with pytest.raises(DataQualityError, match=reason):
        await getattr(StorageLayer(db), method)("INS-1", data)

    assert db.calls == []


async def test_storage_accepts_valid_ohlcv_and_preserves_zero_fallback_semantics() -> None:
    db = FakeDB()

    await StorageLayer(db).write_daily_ohlcv(
        "INS-1",
        {
            "trade_date": 20261203,
            "first_price": 0,
            "high_price": 110,
            "low_price": 90,
            "close_price": 100,
            "volume": 0,
            "trade_count": 0,
        },
    )

    assert len(db.calls) == 1
    assert db.calls[0][1][1:] == (20261203, 0, 110, 90, 100, 0, None, 0)
