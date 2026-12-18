"""Regression tests for the scheduled outcome loop of product signals."""

from __future__ import annotations

import inspect
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from jobs.definitions.product_signal_outcome_job import ProductSignalOutcomeJob
from jobs.job_context import JobContext


def _ctx() -> JobContext:
    return JobContext(job_id="job_product_outcomes", job_name="ProductSignalOutcomeJob")


class _AsyncSessionFactory:
    def __init__(self, session: MagicMock) -> None:
        self.session = session

    def __call__(self):
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=self.session)
        cm.__aexit__ = AsyncMock(return_value=False)
        return cm


@pytest.mark.asyncio
async def test_option_product_outcome_uses_normalized_option_snapshots_and_records_once() -> None:
    pending = [
        17,
        "msp-option-1",
        "اختیار-فولاد-1405",
        "option",
        "options-product-v1",
        "buy",
        "daily",
        100.0,
        0.8,
        0.8,
        None,
        None,
        datetime(2026, 11, 30, 10, 0),
        110.0,
        115.0,
        95.0,
    ]

    pending_result = MagicMock()
    pending_result.fetchall.return_value = [pending]
    history_result = MagicMock()
    history_result.fetchone.return_value = (120.0, 95.0, 108.0)
    update_result = MagicMock()

    session = MagicMock()
    session.execute = AsyncMock(side_effect=[pending_result, history_result, update_result])
    session.commit = AsyncMock()

    with patch("core.database.async_session_factory", _AsyncSessionFactory(session)):
        result = await ProductSignalOutcomeJob().execute(_ctx())

    assert result.success
    assert result.data == {"evaluated": 1, "unavailable": 0, "errors": 0}
    assert session.commit.await_count == 1
    sql = str(session.execute.await_args_list[1].args[0])
    assert "option_snapshots" in sql
    assert "JOIN option_contracts" in sql
    assert "brsapi_symbol_snapshots" not in sql
    update_sql = str(session.execute.await_args_list[2].args[0])
    assert "UPDATE signal_accuracy" in update_sql


@pytest.mark.asyncio
async def test_gold_product_outcome_uses_provider_epoch_history() -> None:
    pending = [
        19,
        "msp-gold-1",
        "XAUUSD",
        "gold",
        "gold-product-v1",
        "buy",
        "intraday",
        2500.0,
        0.8,
        0.8,
        None,
        None,
        datetime(2026, 11, 30, 10, 0),
        2600.0,
        2700.0,
        2450.0,
    ]

    pending_result = MagicMock()
    pending_result.fetchall.return_value = [pending]
    history_result = MagicMock()
    history_result.fetchone.return_value = (2700.0, 2750.0, 2450.0)
    update_result = MagicMock()

    session = MagicMock()
    session.execute = AsyncMock(side_effect=[pending_result, history_result, update_result])
    session.commit = AsyncMock()

    with patch("core.database.async_session_factory", _AsyncSessionFactory(session)):
        result = await ProductSignalOutcomeJob().execute(_ctx())

    assert result.success
    assert result.data == {"evaluated": 1, "unavailable": 0, "errors": 0}
    sql = str(session.execute.await_args_list[1].args[0])
    assert "brsapi_commodity_prices" in sql
    assert "time_unix" in sql
    assert "option_snapshots" not in sql
    assert "UPDATE signal_accuracy" in str(session.execute.await_args_list[2].args[0])


@pytest.mark.asyncio
async def test_product_outcome_job_fails_closed_when_history_is_unavailable() -> None:
    pending = [
        18,
        "msp-option-2",
        "اختیار-فولاد-1405",
        "option",
        "options-product-v1",
        "buy",
        "daily",
        100.0,
        0.8,
        0.8,
        None,
        None,
        datetime(2026, 11, 30, 10, 0),
        110.0,
        115.0,
        95.0,
    ]
    pending_result = MagicMock()
    pending_result.fetchall.return_value = [pending]
    history_result = MagicMock()
    history_result.fetchone.return_value = None
    session = MagicMock()
    session.execute = AsyncMock(side_effect=[pending_result, history_result])
    session.commit = AsyncMock()

    with patch("core.database.async_session_factory", _AsyncSessionFactory(session)):
        result = await ProductSignalOutcomeJob().execute(_ctx())

    assert result.success
    assert result.data == {"evaluated": 0, "unavailable": 1, "errors": 0}
    session.commit.assert_not_awaited()


def test_product_outcome_job_is_registered_and_scheduled_after_normalization() -> None:
    from apps.scheduler.app import SchedulerApp
    from jobs import definitions as job_definitions
    from jobs.registry import job_registry

    job_registry.register_module(job_definitions)
    assert job_registry.get("ProductSignalOutcomeJob") is not None
    source = inspect.getsource(SchedulerApp.start)
    assert '"ProductSignalOutcomeJob"' in source
    assert 'hour=20' in source and 'minute=15' in source

