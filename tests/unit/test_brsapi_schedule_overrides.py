from __future__ import annotations

import pytest

from brsapi.jobs.registry import parse_job_interval_overrides


def test_schedule_overrides_accept_one_minute_to_24_hours() -> None:
    result = parse_job_interval_overrides(
        '{"brsapi_all_symbols": 60, "brsapi_index": 86400}'
    )

    assert result == {"brsapi_all_symbols": 60, "brsapi_index": 86400}


@pytest.mark.parametrize("value", [0, 59, 86401, -60])
def test_schedule_overrides_reject_values_outside_safe_range(value: int) -> None:
    with pytest.raises(ValueError, match="60..86400"):
        parse_job_interval_overrides(f'{{"brsapi_all_symbols": {value}}}')


@pytest.mark.parametrize("raw", ["not-json", "[]", '{"": 60}', '{"job": "fast"}'])
def test_schedule_overrides_reject_malformed_values(raw: str) -> None:
    with pytest.raises(ValueError):
        parse_job_interval_overrides(raw)


@pytest.mark.parametrize("raw", ['{"job": 60.5}', '{"job": 60.1}'])
def test_schedule_overrides_reject_fractional_seconds(raw: str) -> None:
    """A fractional interval must not be silently truncated to one minute."""
    with pytest.raises(ValueError, match="integer"):
        parse_job_interval_overrides(raw)


def test_empty_schedule_override_keeps_repository_defaults() -> None:
    assert parse_job_interval_overrides("") == {}


def test_registry_uses_override_without_mutating_job_definition(monkeypatch) -> None:
    import brsapi.jobs.registry as registry_module

    monkeypatch.setattr(
        registry_module.brsapi_settings,
        "job_intervals",
        '{"brsapi_all_symbols": 60}',
    )
    registry = registry_module.BrsApiJobRegistry()
    job = registry_module.BRsAPI_SYNC_JOBS[0]

    assert job.name == "brsapi_all_symbols"
    assert job.cron == "*/1 8-12 * * *"
    assert registry.effective_cron(job) == 60


def test_registry_rejects_unknown_job_override(monkeypatch) -> None:
    import brsapi.jobs.registry as registry_module

    monkeypatch.setattr(
        registry_module.brsapi_settings,
        "job_intervals",
        '{"brsapi_does_not_exist": 60}',
    )
    registry = registry_module.BrsApiJobRegistry()
    job = registry_module.BRsAPI_SYNC_JOBS[0]

    with pytest.raises(ValueError, match="unknown job"):
        registry.effective_cron(job)


def test_scheduler_owned_data_jobs_accept_the_same_safe_interval_override(monkeypatch) -> None:
    import brsapi.jobs.registry as registry_module

    monkeypatch.setattr(
        registry_module.brsapi_settings,
        "job_intervals",
        '{"SyncNavAllJob": 60, "SyncNavAlertedFundsJob": 86400}',
    )

    assert registry_module.configured_interval_seconds("SyncNavAllJob") == 60
    assert registry_module.configured_interval_seconds("SyncNavAlertedFundsJob") == 86400
    assert registry_module.configured_interval_seconds("SyncAlertedSymbolsJob") is None
