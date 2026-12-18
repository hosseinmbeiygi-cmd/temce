"""Contract tests for the five free AllSymbols market groups."""

from __future__ import annotations


def test_all_symbols_market_types_are_the_documented_five_groups() -> None:
    from brsapi.config import ALL_SYMBOLS_MARKET_TYPES

    assert ALL_SYMBOLS_MARKET_TYPES == ("1", "2", "3", "4", "5")


def test_all_symbols_batch_params_preserve_type_per_request() -> None:
    from brsapi.services.sync_service import all_symbols_batch_params

    assert all_symbols_batch_params() == [
        {"type": "1"},
        {"type": "2"},
        {"type": "3"},
        {"type": "4"},
        {"type": "5"},
    ]


def test_all_symbols_batch_records_retain_market_type() -> None:
    from brsapi.services.sync_service import tag_all_symbols_records

    rows = [{"symbol": "خودرو"}, {"symbol": "وبملت"}]
    tagged = tag_all_symbols_records(rows, "4")

    assert tagged is not rows
    assert tagged == [
        {"symbol": "خودرو", "all_symbols_type": "4"},
        {"symbol": "وبملت", "all_symbols_type": "4"},
    ]
    assert rows == [{"symbol": "خودرو"}, {"symbol": "وبملت"}]


def test_commercial_limits_are_configurable_and_free_defaults_are_safe() -> None:
    from brsapi.config import settings as brsapi_settings

    assert brsapi_settings.global_daily_limit >= 1
    assert brsapi_settings.global_5min_limit >= 1
    assert brsapi_settings.all_symbols_request_types == "1,2,3,4,5"


def test_snapshot_schema_keeps_the_provider_group() -> None:
    from brsapi.models import SymbolSnapshotModel

    assert "all_symbols_type" in SymbolSnapshotModel.__table__.columns
