from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import pytest

from services.dynamic_weighting import BASE_WEIGHTS, MarketSignalProvider


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows


class _NestedSavepoint:
    async def __aenter__(self):
        return self

    async def __aexit__(self, _exc_type, _exc, _traceback):
        return False


class _Session:
    def __init__(self, index_rows, snapshot_rows, index_error=False, volume_error=False):
        self.index_rows = index_rows
        self.snapshot_rows = snapshot_rows
        self.index_error = index_error
        self.volume_error = volume_error
        self.sql = []

    def begin_nested(self):
        return _NestedSavepoint()

    async def execute(self, statement):
        query = str(statement)
        self.sql.append(query)
        if "brsapi_index_values" in query:
            if self.index_error:
                raise RuntimeError("index source unavailable")
            return _Result(self.index_rows)
        if self.volume_error:
            raise RuntimeError("snapshot source unavailable")

        # Simulate the database result for the corrected window query. The
        # baseline query returns raw snapshots and therefore double-counts A.
        if "ROW_NUMBER" in query.upper():
            latest = {}
            for value, created_at, symbol, row_id in self.snapshot_rows:
                day = created_at.date()
                key = (symbol, day)
                if key not in latest or row_id > latest[key][2]:
                    latest[key] = (float(value), day, row_id)
            daily = {}
            for value, day, _row_id in latest.values():
                daily[day] = daily.get(day, 0.0) + value
            rows = [(value, day) for day, value in sorted(daily.items(), reverse=True)[:21]]
            return _Result(rows)
        return _Result(self.snapshot_rows)


def _snapshots():
    start = datetime(2026, 8, 10, 12, 0)
    rows = [
        (999.0, start, "A", 1),
        (100.0, start, "A", 2),
        (50.0, start - timedelta(minutes=2), "B", 3),
        (80.0, start - timedelta(days=1), "A", 4),
        (20.0, start - timedelta(days=1), "B", 5),
        (70.0, start - timedelta(days=2), "A", 6),
        (30.0, start - timedelta(days=2), "B", 7),
    ]
    rows.extend(
        (100.0, start - timedelta(days=day), "A", day + 10)
        for day in range(3, 23)
    )
    return rows


def test_sc02_reads_index_value_deduplicates_snapshots_and_limits_history():
    session = _Session(
        index_rows=[
            (105.0, datetime(2026, 8, 10, 12, 0)),
            (100.0, datetime(2026, 8, 9, 12, 0)),
        ],
        snapshot_rows=_snapshots(),
    )
    provider = MarketSignalProvider(session)

    index = asyncio.run(provider.get_index_signal())
    volume = asyncio.run(provider.get_volume_signal())

    assert index["available"] is True
    assert index["change_3d"] == pytest.approx(5.0)
    assert volume["volume_ratio"] == pytest.approx(1.5)

    index_sql, volume_sql = session.sql
    assert "index_value" in index_sql
    assert "SELECT value," not in index_sql
    assert "LIMIT 4" in index_sql.upper()
    assert "ROW_NUMBER" in volume_sql.upper()
    assert "ORDER BY CREATED_AT DESC, ID DESC" in volume_sql.upper()
    assert "LIMIT 21" in volume_sql.upper()


def test_sc02_keeps_valid_volume_when_index_source_fails():
    session = _Session(
        index_rows=[],
        snapshot_rows=_snapshots(),
        index_error=True,
    )
    provider = MarketSignalProvider(session)

    index = asyncio.run(provider.get_index_signal())
    volume = asyncio.run(provider.get_volume_signal())

    assert index["available"] is False
    assert volume["available"] is True
    assert volume["volume_ratio"] == pytest.approx(1.5)


def test_sc02_keeps_valid_index_adjustment_when_snapshot_source_fails():
    session = _Session(
        index_rows=[
            (100.0, datetime(2026, 8, 10, 12, 0)),
            (99.5, datetime(2026, 8, 9, 12, 0)),
        ],
        snapshot_rows=[],
        volume_error=True,
    )
    provider = MarketSignalProvider(session)

    index = asyncio.run(provider.get_index_signal())
    volume = asyncio.run(provider.get_volume_signal())

    assert index["available"] is True
    assert volume["available"] is False
    assert volume["volume_ratio"] == pytest.approx(1.0)

    # A valid low-volatility index signal still produces its adjustment.
    from services.dynamic_weighting import DynamicWeighting

    service = DynamicWeighting(session)
    service._provider = provider
    weights = asyncio.run(service.compute())
    assert weights["technical"] < BASE_WEIGHTS["technical"]
    assert weights["fundamental"] > BASE_WEIGHTS["fundamental"]
