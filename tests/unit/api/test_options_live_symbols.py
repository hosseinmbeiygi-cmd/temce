from __future__ import annotations

from decimal import Decimal

import pytest

from apps.api.endpoints.options import live_symbols


class _Result:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows

    def fetchall(self) -> list[tuple[object, ...]]:
        return self._rows


class _Session:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows
        self.statement = ""

    async def __aenter__(self) -> _Session:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    async def execute(self, statement: object) -> _Result:
        self.statement = str(statement)
        return _Result(self.rows)


@pytest.mark.asyncio
async def test_live_symbols_serializes_feed_side_and_moneyness_aggregates(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _Session([
        (
            "فولاد",
            10,
            100_000,
            1_000,
            4,
            6,
            30_000,
            70_000,
            Decimal("1200"),
            3,
            4,
            3,
        )
    ])
    monkeypatch.setattr("core.database.async_session_factory", lambda: session)

    response = await live_symbols()

    assert response.success is True
    assert response.data[0]["call_volume"] == 30_000
    assert response.data[0]["put_volume"] == 70_000
    assert response.data[0]["open_interest"] == Decimal("1200")
    assert response.data[0]["itm_contracts"] == 3
    assert "FILTER" in session.statement
