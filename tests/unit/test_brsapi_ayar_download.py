from __future__ import annotations

from scripts.download_brsapi_ayar_history import summarize_history_payload
from scripts.download_brsapi_symbol_history import _safe_filename
from scripts.download_brsapi_trade_days_background import should_fetch_transaction_day
from scripts.import_all_intraday_archives import existing_totals_sql
from scripts.import_brsapi_transaction_artifacts import validate_transaction_payload


def test_summarize_history_payload_handles_history_list_and_persian_date_values() -> None:
    payload = [
        {"date": "1404-09-19", "time": "12:30:00", "pc": 1234},
        {"date": "1404-09-18", "time": "12:30:00", "pc": 1200},
        {"date": "1404-09-19", "time": "12:29:00", "pc": 1230},
    ]

    summary = summarize_history_payload(payload)

    assert summary["record_count"] == 3
    assert summary["unique_date_count"] == 2
    assert summary["min_date"] == "1404-09-18"
    assert summary["max_date"] == "1404-09-19"


def test_summarize_history_payload_accepts_common_wrapped_payload() -> None:
    payload = {"data": [{"date": "1404-09-19"}]}

    summary = summarize_history_payload(payload)

    assert summary["record_count"] == 1
    assert summary["unique_date_count"] == 1
    assert summary["min_date"] == "1404-09-19"
    assert summary["max_date"] == "1404-09-19"


def test_symbol_artifact_filename_cannot_escape_output_directory() -> None:
    assert _safe_filename("موج/../history") == "موج_history"
    assert _safe_filename("") == "symbol"


def test_transaction_day_is_missing_when_no_stored_rows_exist() -> None:
    assert should_fetch_transaction_day((100, 1_000), None) is True


def test_transaction_day_is_complete_only_when_count_and_volume_match() -> None:
    expected = (100, 1_000)
    assert should_fetch_transaction_day(expected, (100, 1_000)) is False
    assert should_fetch_transaction_day(expected, (99, 1_000)) is True
    assert should_fetch_transaction_day(expected, (100, 999)) is True


def test_existing_db_day_is_not_refetched_when_preflight_only_checks_presence() -> None:
    assert should_fetch_transaction_day((100, 1_000), None, db_day_present=True) is False


def test_brsapi_transaction_payload_must_match_history_totals() -> None:
    payload = [
        {"row": 1, "time": "09:00:01", "volume": 10, "price": 100, "canceled": 0},
        {"row": 2, "time": "09:00:02", "volume": 20, "price": 101, "canceled": 0},
    ]

    rows = validate_transaction_payload(payload, expected=(2, 30))

    assert len(rows) == 2
    assert sum(row[2] for row in rows) == 30


def test_brsapi_transaction_payload_mismatch_is_rejected() -> None:
    payload = [{"row": 1, "time": "09:00:01", "volume": 10, "price": 100, "canceled": 0}]

    try:
        validate_transaction_payload(payload, expected=(2, 30))
    except ValueError as exc:
        assert "mismatch" in str(exc)
    else:
        raise AssertionError("mismatched provider data must be rejected")


def test_archive_totals_query_uses_instrument_partition_first() -> None:
    query = existing_totals_sql()

    assert "gregorian_date = ANY(%s::date[])" in query
    assert "symbol=%s" in query
    assert "OR symbol=ANY" not in query
