"""Contract tests for API-owned background job startup."""

from apps.api.app import _should_start_api_background_jobs


def test_api_background_jobs_require_database_and_scheduler_ownership() -> None:
    assert _should_start_api_background_jobs(db_ready=True, scheduler_enabled=True) is True
    assert _should_start_api_background_jobs(db_ready=False, scheduler_enabled=True) is False
    assert _should_start_api_background_jobs(db_ready=True, scheduler_enabled=False) is False


def test_api_background_jobs_require_current_schema() -> None:
    assert _should_start_api_background_jobs(
        db_ready=True,
        scheduler_enabled=True,
        schema_ready=False,
    ) is False
