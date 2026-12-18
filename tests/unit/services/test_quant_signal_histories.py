from __future__ import annotations

from types import SimpleNamespace

import pytest

from services.quant_signal_orchestrator import QuantSignalOrchestrator


class _SessionContext:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *_args):
        return False


class _Result:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows


class _Session:
    def __init__(self, rows):
        self.rows = rows
        self.statements: list[str] = []

    async def execute(self, statement, _params):
        self.statements.append(str(statement))
        return _Result(self.rows)


@pytest.mark.asyncio
async def test_fetch_symbol_histories_limits_each_symbol_independently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _Session([
        ("A", 100.0, 99.0, 101.0, 98.0, 1_000.0),
        ("B", 200.0, 199.0, 201.0, 198.0, 2_000.0),
    ])
    monkeypatch.setattr(
        "core.database.async_session_factory",
        lambda: _SessionContext(session),
    )

    history = await QuantSignalOrchestrator()._fetch_symbol_histories([
        SimpleNamespace(symbol="A", market="stock"),
        SimpleNamespace(symbol="B", market="stock"),
    ])

    assert set(history) == {"A", "B"}
    assert history["A"]["volumes"] == [1_000.0]
    assert history["B"]["volumes"] == [2_000.0]
    assert len(session.statements) == 1
    assert "LATERAL" in session.statements[0]
    assert "LIMIT :history_limit" in session.statements[0]
    assert "LIMIT 2000" not in session.statements[0]
