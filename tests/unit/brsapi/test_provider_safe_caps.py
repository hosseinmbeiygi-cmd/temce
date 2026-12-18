"""Regression tests for provider-safe BrsApi request caps."""

from __future__ import annotations

import importlib

import pytest

from brsapi.rate_limiter import DEFAULT_GLOBAL_5MIN_LIMIT, DEFAULT_GLOBAL_DAILY_LIMIT


def test_free_tier_defaults_are_provider_safe() -> None:
    assert DEFAULT_GLOBAL_DAILY_LIMIT == 5_000
    assert DEFAULT_GLOBAL_5MIN_LIMIT == 1_000


def test_fund_intraday_runner_rejects_cap_above_provider_limit() -> None:
    runner = importlib.import_module("scripts.sync_all_funds_intraday_capped")

    with pytest.raises(ValueError, match="daily limit"):
        runner.validate_request_cap(DEFAULT_GLOBAL_DAILY_LIMIT + 1)

    assert runner.validate_request_cap(DEFAULT_GLOBAL_DAILY_LIMIT) == DEFAULT_GLOBAL_DAILY_LIMIT


def test_update_all_tables_uses_brsapi_free_tier_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    runner = importlib.import_module("scripts.update_all_tables_today")

    monkeypatch.setattr(
        runner,
        "BrsApiSettings",
        lambda: type("Settings", (), {"global_daily_limit": DEFAULT_GLOBAL_DAILY_LIMIT})(),
    )

    assert runner.resolve_provider_daily_limit() == DEFAULT_GLOBAL_DAILY_LIMIT


def test_direct_fund_backfill_budget_stops_at_provider_safe_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BRSAPI_API_KEY", "test-key")
    monkeypatch.setenv("DB_PASSWORD", "test-password")
    runner = importlib.import_module("scripts.backfill_funds_only")

    with pytest.raises(ValueError, match="daily limit"):
        runner.RequestBudget(DEFAULT_GLOBAL_DAILY_LIMIT + 1)

    budget = runner.RequestBudget(2)
    budget.reserve()
    budget.reserve()
    with pytest.raises(runner.RequestBudgetExhausted):
        budget.reserve()
