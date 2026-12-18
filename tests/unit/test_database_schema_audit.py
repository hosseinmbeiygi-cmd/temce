from __future__ import annotations

from scripts.database_schema_audit import (
    build_instrument_table_matrix,
    build_schema_diff,
    build_unmanaged_table_inventory,
    classify_instrument_identity,
    classify_instrument_scope,
    merge_database_table_names,
)


def test_schema_audit_includes_partitioned_market_parents() -> None:
    assert merge_database_table_names(
        inspector_tables=["users", "brsapi_symbol_snapshots"],
        catalog_tables=["daily_history", "intraday_trades"],
    ) == ["brsapi_symbol_snapshots", "daily_history", "intraday_trades", "users"]


def test_schema_diff_separates_unmanaged_tables_from_missing_orm_tables() -> None:
    diff = build_schema_diff(
        orm_tables={"quotes": {"id", "instrument_id"}, "users": {"id"}},
        database_tables={
            "quotes": {"id", "instrument_id", "symbol"},
            "users": {"id"},
            "legacy_quotes": {"id", "symbol"},
        },
    )

    assert diff["orm_tables_missing_in_database"] == []
    assert diff["database_tables_unmanaged_by_orm"] == ["legacy_quotes"]
    assert diff["extra_database_columns"] == {"quotes": ["symbol"]}
    assert diff["destructive_actions"] == []


def test_instrument_scope_flags_market_tables_without_central_key() -> None:
    result = classify_instrument_scope(
        {
            "brsapi_symbol_snapshots": {"id", "instrument_id", "symbol"},
            "brsapi_codal_attachments": {"id", "symbol"},
            "brsapi_raw_payloads": {"id", "payload"},
            "users": {"id", "email"},
        }
    )

    assert result["required_tables"] == [
        "brsapi_codal_attachments",
        "brsapi_symbol_snapshots",
    ]
    assert result["missing_instrument_id"] == ["brsapi_codal_attachments"]
    assert result["excluded_tables"] == ["brsapi_raw_payloads", "users"]


def test_instrument_scope_does_not_infer_identity_for_non_market_tables() -> None:
    result = classify_instrument_scope(
        {
            "brsapi_daily_usage": {"id", "usage_date"},
            "brsapi_sync_log": {"id", "endpoint"},
            "brsapi_index_values": {"id", "index_value"},
            "instrument_master": {"id", "l18"},
        }
    )

    assert result["required_tables"] == []
    assert result["missing_instrument_id"] == []


def test_instrument_identity_audit_separates_legacy_and_canonical_references() -> None:
    result = classify_instrument_identity(
        database_tables={
            "quotes": {"id", "instrument_id"},
            "legacy_quotes": {"id", "instrument_id"},
            "instrument_master": {"id"},
        },
        foreign_keys={
            "quotes": [{"referred_table": "instrument_master"}],
            "legacy_quotes": [{"referred_table": "instruments"}],
        },
    )

    assert result["canonical_fk_tables"] == ["quotes"]
    assert result["legacy_fk_tables"] == ["legacy_quotes"]
    assert result["unconstrained_instrument_id_tables"] == []


def test_instrument_table_matrix_exposes_mapping_evidence_without_inference() -> None:
    result = build_instrument_table_matrix(
        database_tables={
            "quotes": {"id", "instrument_id", "symbol"},
            "legacy_quotes": {"id", "instrument_id", "isin"},
            "brsapi_symbol_snapshots": {"id", "symbol"},
            "users": {"id", "email"},
        },
        foreign_keys={
            "quotes": [{"referred_table": "instrument_master"}],
            "legacy_quotes": [{"referred_table": "instruments"}],
        },
        row_estimates={"quotes": 12, "legacy_quotes": None, "brsapi_symbol_snapshots": 900},
    )

    assert result == [
        {
            "table": "brsapi_symbol_snapshots",
            "required": True,
            "has_instrument_id": False,
            "identity_reference": "unconstrained",
            "has_symbol": True,
            "has_isin": False,
            "row_estimate": 900,
        },
        {
            "table": "legacy_quotes",
            "required": True,
            "has_instrument_id": True,
            "identity_reference": "legacy_instruments",
            "has_symbol": False,
            "has_isin": True,
            "row_estimate": None,
        },
        {
            "table": "quotes",
            "required": True,
            "has_instrument_id": True,
            "identity_reference": "instrument_master",
            "has_symbol": True,
            "has_isin": False,
            "row_estimate": 12,
        },
    ]


def test_unmanaged_inventory_distinguishes_zero_and_unknown_estimates() -> None:
    result = build_unmanaged_table_inventory(
        orm_tables={"users": {"id"}},
        database_tables={
            "legacy_empty": {"id", "symbol"},
            "legacy_unknown": {"id", "symbol"},
            "users": {"id"},
        },
        row_estimates={"legacy_empty": 0, "legacy_unknown": None},
    )

    assert result == [
        {
            "table": "legacy_empty",
            "row_estimate": 0,
            "estimate_known": True,
            "estimated_empty": True,
            "instrument_data": True,
        },
        {
            "table": "legacy_unknown",
            "row_estimate": None,
            "estimate_known": False,
            "estimated_empty": False,
            "instrument_data": True,
        },
    ]
