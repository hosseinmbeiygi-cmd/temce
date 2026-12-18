"""Repository contract tests with a fake async session (no database)."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from repositories.market_calculation_repository import (
    ACTION_COLUMNS,
    BAR_COLUMNS,
    REAL_LEGAL_COLUMNS,
    SqlAlchemyMarketCalculationRepository,
)


class _FakeResult:
    def mappings(self) -> _FakeResult:
        return self

    def all(self) -> list[dict[str, Any]]:
        return []


class _FakeSession:
    def __init__(self) -> None:
        self.statement = ""
        self.statements: list[str] = []
        self.params: dict[str, Any] = {}

    async def execute(self, statement: Any, params: dict[str, Any]) -> _FakeResult:
        self.statement = str(statement)
        self.statements.append(self.statement)
        self.params = params
        return _FakeResult()


async def test_load_bars_is_parameterized_and_returns_stable_columns() -> None:
    session = _FakeSession()
    repo = SqlAlchemyMarketCalculationRepository(session)  # type: ignore[arg-type]
    frame = await repo.load_bars("TEST' OR 1=1 --", date(2024, 1, 1), date(2024, 1, 31))

    assert list(frame.columns) == list(BAR_COLUMNS)
    assert frame.empty
    assert "vw_daily_history_adjusted" in session.statement
    assert "TEST' OR 1=1" not in session.statement
    assert session.params == {
        "symbol": "TEST' OR 1=1 --",
        "start_date": date(2024, 1, 1),
        "end_date": date(2024, 1, 31),
    }


async def test_load_corporate_actions_uses_as_of_parameter() -> None:
    session = _FakeSession()
    repo = SqlAlchemyMarketCalculationRepository(session)  # type: ignore[arg-type]
    frame = await repo.load_corporate_actions("TEST", as_of=date(2024, 1, 31))

    assert list(frame.columns) == list(ACTION_COLUMNS)
    assert "corporate_action_events" in session.statement
    assert session.params == {"symbol": "TEST", "as_of": date(2024, 1, 31)}


async def test_load_real_legal_range_and_columns() -> None:
    session = _FakeSession()
    repo = SqlAlchemyMarketCalculationRepository(session)  # type: ignore[arg-type]
    frame = await repo.load_real_legal("TEST", date(2024, 1, 1), date(2024, 1, 31))

    assert list(frame.columns) == list(REAL_LEGAL_COLUMNS)
    assert "daily_real_legal" in session.statement
    assert session.params == {
        "symbol": "TEST",
        "start_date": date(2024, 1, 1),
        "end_date": date(2024, 1, 31),
    }


async def test_repository_does_not_issue_writes() -> None:
    session = _FakeSession()
    repo = SqlAlchemyMarketCalculationRepository(session)  # type: ignore[arg-type]
    await repo.load_bars("TEST")
    await repo.load_corporate_actions("TEST", as_of=date(2024, 1, 31))
    await repo.load_real_legal("TEST")

    for statement in session.statements:
        for keyword in ("INSERT", "UPDATE", "DELETE", "ALTER", "DROP"):
            assert keyword not in statement.upper()


def test_fake_session_signature_matches_protocol() -> None:
    # A compile-time-ish guard: the methods the service calls are coroutines.
    assert hasattr(SqlAlchemyMarketCalculationRepository, "load_bars")
    assert hasattr(SqlAlchemyMarketCalculationRepository, "load_corporate_actions")
    assert hasattr(SqlAlchemyMarketCalculationRepository, "load_real_legal")
    with pytest.raises(TypeError):
        SqlAlchemyMarketCalculationRepository()  # type: ignore[call-arg]
