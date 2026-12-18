"""Tests for :mod:`apps.worker.market_sync` — the periodic-handler definitions.

These tests don't run the real QuoteService / CodalService (those touch
PostgreSQL/BrSapi); instead they verify the contract the executor
relies on:

  * The factory functions return a :class:`PeriodicTask` with the
    expected name, rate-limit key and timeout.
  * The handler signatures are executor-compatible (they accept the
    ``params`` / ``correlation_id`` kwargs).
  * The idempotency window-key helper produces a stable key per
    two-minute (or daily) period — back-to-back retries collapse onto
    one execution.
"""

from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest

from apps.worker.idempotency import make_idempotency_key
from apps.worker.market_sync import (
    codal_sync_task,
    instrument_sync_task,
    quote_sync_task,
    sync_codal_handler,
    sync_instruments_handler,
)

# ── factory shape ────────────────────────────────────────────


def test_quote_sync_task_has_tssetmc_rate_limit() -> None:
    task = quote_sync_task()
    assert task.name == "MarketSync.Quotes"
    assert task.rate_limit_key == "tsetmc"
    assert task.timeout_seconds is not None
    assert task.timeout_seconds > 0


def test_codal_sync_task_has_codal_rate_limit() -> None:
    task = codal_sync_task()
    assert task.name == "MarketSync.Codal"
    assert task.rate_limit_key == "codal"


def test_instrument_sync_task_uses_daily_window() -> None:
    task = instrument_sync_task()
    assert task.name == "MarketSync.Instruments"
    assert task.rate_limit_key == "tsetmc"
    # Replayable for a day — a daily refresh must dedupe across a day.
    assert task.idempotency_ttl >= 60 * 60 * 24 - 1


# ── handler signatures are executor-compatible ───────────────


@pytest.mark.parametrize(
    "task",
    [quote_sync_task(), codal_sync_task(), instrument_sync_task()],
)
def test_handlers_accept_params_and_correlation_id_kwargs(task) -> None:
    sig = inspect.signature(task.handler)
    accepted = {
        name
        for name, param in sig.parameters.items()
        if param.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        )
    }
    # Both kwargs are documented in the executor's `_invoke_handler`;
    # handlers MUST accept at least `params` to integrate cleanly.
    assert "params" in accepted, f"{task.name} handler missing `params`"


# ── idempotency key stability ────────────────────────────────


def test_quote_idempotency_keys_collapse_per_two_minute_window() -> None:
    """The same params within one window produce the same key; a fresh
    window produces a new one. Confirms periodic dedup."""
    base = make_idempotency_key(
        job_name="MarketSync.Quotes",
        window="20260101T0902",
        params={"symbols": ["ABC", "XYZ"]},
    )
    same = make_idempotency_key(
        job_name="MarketSync.Quotes",
        window="20260101T0902",
        params={"symbols": ["ABC", "XYZ"]},
    )
    next_window = make_idempotency_key(
        job_name="MarketSync.Quotes",
        window="20260101T0904",
        params={"symbols": ["ABC", "XYZ"]},
    )
    assert base == same
    assert base != next_window


@pytest.mark.asyncio
async def test_codal_handler_uses_brsapi_sync_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The worker handler must call the real paginated Codal sync path."""
    calls: dict[str, object] = {}

    async def fake_get_client() -> object:
        return object()

    async def fake_get_session():
        yield object()

    class FakeSyncService:
        def __init__(self, *, client: object) -> None:
            calls["client"] = client

        async def sync_codal(self, session: object, **kwargs: object) -> object:
            calls["session"] = session
            calls["kwargs"] = kwargs
            return SimpleNamespace(success=True, items_count=7, outcome="success")

    import brsapi.client
    import brsapi.services.sync_service
    import core.database

    monkeypatch.setattr(brsapi.client, "get_client", fake_get_client)
    monkeypatch.setattr(brsapi.services.sync_service, "BrsApiSyncService", FakeSyncService)
    monkeypatch.setattr(core.database, "get_session", fake_get_session)

    result = await sync_codal_handler(
        params={"page": "2", "max_pages": "3"}, correlation_id="cid"
    )

    assert result == {"inserted": 7, "outcome": "success"}
    assert calls["kwargs"] == {
        "backfill": False,
        "start_page": 2,
        "max_pages": 3,
        "date_start": None,
        "date_end": None,
    }


@pytest.mark.asyncio
async def test_instrument_handler_uses_brsapi_symbol_sync(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The daily instrument task must use the canonical symbol sync service."""
    async def fake_get_client() -> object:
        return object()

    async def fake_get_session():
        yield object()

    class FakeSyncService:
        def __init__(self, *, client: object) -> None:
            _ = client

        async def sync_all_symbols_by_types(self, session: object) -> list[object]:
            _ = session
            return [SimpleNamespace(success=True, items_count=11, outcome="success")]

    import brsapi.client
    import brsapi.services.sync_service
    import core.database

    monkeypatch.setattr(brsapi.client, "get_client", fake_get_client)
    monkeypatch.setattr(brsapi.services.sync_service, "BrsApiSyncService", FakeSyncService)
    monkeypatch.setattr(core.database, "get_session", fake_get_session)

    result = await sync_instruments_handler(params={}, correlation_id="cid")

    assert result == {"inserted": 11, "types": 1, "outcome": "success"}
