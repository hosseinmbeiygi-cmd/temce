"""Safety contract for the legacy full-update command."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from scripts.brsapi_full_update import (
    BrsApiFullUpdater,
    DailyRateLimiter,
    DualRateLimiter,
    UpdateResult,
    WindowRateLimiter,
    run_bounded_operation,
    update_exit_code,
)


def test_full_update_defaults_to_private_free_tier_limits() -> None:
    limiter = DualRateLimiter()

    assert limiter.daily.daily_max == 5000
    assert limiter.window.max_requests == 1000


def test_full_update_never_truncates_tables_by_default() -> None:
    """Live refresh must preserve existing rows and use upsert semantics."""
    import inspect

    parameter = inspect.signature(BrsApiFullUpdater._sync_bulk).parameters["truncate_first"]
    assert parameter.default is False


def test_full_update_bulk_sync_exposes_incremental_commit_controls() -> None:
    import inspect

    parameters = inspect.signature(BrsApiFullUpdater._sync_bulk).parameters
    assert parameters["commit_each_batch"].default is False
    assert parameters["batch_size"].default == 500


@pytest.mark.asyncio
async def test_full_update_can_commit_large_batches_without_truncating(monkeypatch) -> None:
    class FakeSession:
        commit = AsyncMock()
        flush = AsyncMock()

    class FakeModel:
        __tablename__ = "brsapi_symbol_snapshots"

    class FakeRepository:
        def __init__(self, _session, _model) -> None:
            pass

        async def bulk_insert(self, records):
            return len(records)

    monkeypatch.setattr("scripts.brsapi_full_update.BulkUpsertRepository", FakeRepository)
    updater = BrsApiFullUpdater(client=object())
    records = [{"symbol": f"S{i}"} for i in range(3)]

    stored = await updater._store(
        FakeSession(),
        "AllSymbols",
        records,
        FakeModel,
        commit_each_batch=True,
        batch_size=2,
    )

    assert stored == 3
    assert FakeSession.commit.await_count == 2
    FakeSession.flush.assert_not_awaited()


@pytest.mark.parametrize("value", [5001, 10_000])
def test_full_update_rejects_unsafe_daily_limit(value: int) -> None:
    with pytest.raises(ValueError, match="5000"):
        DailyRateLimiter(daily_max=value)


@pytest.mark.parametrize("value", [1001, 5000])
def test_full_update_rejects_unsafe_window_limit(value: int) -> None:
    with pytest.raises(ValueError, match="1000"):
        WindowRateLimiter(max_requests=value)


@pytest.mark.asyncio
async def test_full_update_bounds_provider_operations() -> None:
    async def hanging_operation():
        await asyncio.sleep(0.05)

    with pytest.raises(asyncio.TimeoutError):
        await run_bounded_operation(hanging_operation, timeout_seconds=0.001)


@pytest.mark.asyncio
async def test_full_update_dry_run_does_not_scan_per_symbol_database_queries(monkeypatch) -> None:
    """Dry-run must be planning-only and must not block on a large DB scan."""
    import scripts.brsapi_full_update as module

    async def forbidden_query(*_args, **_kwargs):
        raise AssertionError("dry-run must not scan per-symbol tables")

    monkeypatch.setattr(module, "get_all_symbols", forbidden_query)
    updater = BrsApiFullUpdater(client=object(), dry_run=True)

    results = await updater.run(object(), tables=set(), max_symbols=1)

    assert results == []


def test_full_update_returns_failure_exit_code_when_any_endpoint_fails() -> None:
    assert update_exit_code([UpdateResult(endpoint="ok", success=True)]) == 0
    assert update_exit_code([UpdateResult(endpoint="failed", success=False)]) == 1
