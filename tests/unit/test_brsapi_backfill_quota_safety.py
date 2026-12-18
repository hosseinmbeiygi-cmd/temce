from __future__ import annotations

import pytest


def test_intraday_backfill_rejects_a_cap_above_the_configured_daily_ceiling() -> None:
    from scripts.backfill_intraday_funds import validate_request_cap

    assert validate_request_cap(1500, daily_limit=1500) == 1500
    with pytest.raises(ValueError, match="daily limit"):
        validate_request_cap(1501, daily_limit=1500)


def test_midnight_runner_divides_only_remaining_quota_between_workers() -> None:
    from scripts.quota_midnight_runner import worker_cap_for_remaining

    assert worker_cap_for_remaining(1500, worker_count=5) == 300
    assert worker_cap_for_remaining(1499, worker_count=5) == 299
    assert worker_cap_for_remaining(0, worker_count=5) == 0

