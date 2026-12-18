from __future__ import annotations

import argparse

import pytest

from brsapi.rate_limiter import DEFAULT_GLOBAL_DAILY_LIMIT
from scripts.backfill_trades_6mo import validate_request_cap
from scripts.full_update_8000 import validate_run_limit
from scripts.sync_master_run import parse_daily_limit


def test_legacy_script_caps_share_the_shared_daily_cap_ceiling() -> None:
    assert DEFAULT_GLOBAL_DAILY_LIMIT == 5000
    assert validate_request_cap(DEFAULT_GLOBAL_DAILY_LIMIT) == DEFAULT_GLOBAL_DAILY_LIMIT
    assert validate_run_limit(DEFAULT_GLOBAL_DAILY_LIMIT) == DEFAULT_GLOBAL_DAILY_LIMIT
    assert parse_daily_limit(str(DEFAULT_GLOBAL_DAILY_LIMIT)) == DEFAULT_GLOBAL_DAILY_LIMIT


@pytest.mark.parametrize("validator", [validate_request_cap, validate_run_limit])
def test_legacy_script_caps_reject_values_above_the_shared_daily_cap(validator) -> None:
    with pytest.raises(ValueError, match="5000"):
        validator(DEFAULT_GLOBAL_DAILY_LIMIT + 1)


def test_master_sync_argument_rejects_values_above_the_shared_daily_cap() -> None:
    with pytest.raises(argparse.ArgumentTypeError, match="5000"):
        parse_daily_limit(str(DEFAULT_GLOBAL_DAILY_LIMIT + 1))
