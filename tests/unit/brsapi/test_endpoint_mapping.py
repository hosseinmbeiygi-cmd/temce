from __future__ import annotations

from brsapi.config import BrsApiEndpoints
from brsapi.jobs.registry import BRsAPI_SYNC_JOBS, BrsApiJobRegistry


def test_shared_history_path_keeps_price_and_real_legal_contracts_separate() -> None:
    registry = BrsApiJobRegistry()

    assert registry._get_parser(BrsApiEndpoints.HISTORY_PRICE).__name__ == "parse_history_price"
    assert registry._get_parser(BrsApiEndpoints.HISTORY_REALLEGAL).__name__ == "parse_history_real_legal"
    assert registry._get_model(BrsApiEndpoints.HISTORY_PRICE).__tablename__ == "brsapi_historical_daily"
    assert registry._get_model(BrsApiEndpoints.HISTORY_REALLEGAL).__tablename__ == "brsapi_historical_real_legal"


def test_removed_provider_jobs_are_disabled_fail_closed() -> None:
    jobs = {job.name: job for job in BRsAPI_SYNC_JOBS}

    assert jobs["brsapi_gold_currency_pro"].enabled is False
    assert jobs["brsapi_gold_coin_history"].enabled is False
    assert jobs["brsapi_currency_history"].enabled is False
