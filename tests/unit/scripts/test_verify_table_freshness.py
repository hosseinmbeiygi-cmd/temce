import asyncio
import sys
from types import SimpleNamespace

import pytest

from scripts import verify_table_freshness


@pytest.mark.asyncio
async def test_table_has_rows_uses_bounded_probe_before_expensive_aggregate():
    calls = []

    class FakeConnection:
        async def fetchrow(self, query):
            calls.append(query)
            return None

    assert await verify_table_freshness._table_has_rows(FakeConnection(), "empty_table") is False
    assert len(calls) == 1
    assert "LIMIT 1" in calls[0]


def test_main_exits_nonzero_when_freshness_finds_problem_tables(monkeypatch):
    def fake_run(coro):
        # The real runner would await this coroutine.  Close it when the fake
        # runner short-circuits so the test does not leak an un-awaited object.
        coro.close()
        return 2

    monkeypatch.setattr(verify_table_freshness.asyncio, "run", fake_run)
    monkeypatch.setattr("sys.argv", ["verify_table_freshness.py"])

    with pytest.raises(SystemExit) as exc_info:
        verify_table_freshness.main()

    assert exc_info.value.code == 1


@pytest.mark.asyncio
async def test_verify_uses_read_only_connection_and_statement_timeout(monkeypatch):
    calls: dict[str, object] = {}

    class FakeConnection:
        async def fetch(self, _query):
            return []

        async def close(self):
            return None

    async def fake_connect(url, **kwargs):
        calls["url"] = url
        calls["kwargs"] = kwargs
        return FakeConnection()

    monkeypatch.setitem(sys.modules, "asyncpg", SimpleNamespace(connect=fake_connect))

    result = await verify_table_freshness.verify(False)

    assert result == 0
    assert calls["kwargs"] == {
        "timeout": 15,
        "server_settings": {
            "default_transaction_read_only": "on",
            "statement_timeout": "5000",
        },
    }


@pytest.mark.asyncio
async def test_verify_has_a_total_timeout_and_closes_connection(monkeypatch):
    state = {"closed": False}

    class SlowConnection:
        async def fetch(self, _query):
            await asyncio.sleep(1)
            return []

        async def close(self):
            state["closed"] = True

    async def fake_connect(_url, **_kwargs):
        return SlowConnection()

    monkeypatch.setitem(sys.modules, "asyncpg", SimpleNamespace(connect=fake_connect))

    result = await verify_table_freshness.verify(False, max_seconds=0.01)

    assert result == 2
    assert state["closed"] is True
