from scripts.alembic_drift_report import build_migration_plan, classify_alembic_output


def test_classifies_alembic_drift_and_excludes_serial_sequence_noise() -> None:
    output = "\n".join(
        [
            "INFO Detected sequence named 'foo_id_seq' as owned by integer column 'foo(id)', assuming SERIAL and omitting",
            "INFO Detected type change from NUMERIC(precision=24, scale=8) to Float() on 'signals.confidence'",
            "INFO Detected NOT NULL on column 'symbol_alerts.created_at'",
            "INFO Detected column comment 'fund_nav_history.nav_redemption'",
            "INFO Detected added index 'ix_funds_symbol' on '(symbol,)'",
            "INFO Detected changed index 'ix_signals_date' on 'signals': expression #1 'signal_date DESC' to 'signal_date'",
            "INFO Detected added unique constraint 'uq_intraday_source_key' on '(source_key, gregorian_date)'",
            "INFO Detected added unique constraint None on '(token_hash,)'",
        ]
    )

    report = classify_alembic_output(output)

    assert report["total_detected"] == 8
    assert report["categories"] == {
        "informational_serial_sequence": 1,
        "type_change": 1,
        "nullable_change": 1,
        "column_comment": 1,
        "index_added": 1,
        "index_changed": 1,
        "unique_constraint_added": 2,
    }
    assert report["actionable_detected"] == 7
    assert report["risk_summary"]["high"] == 4
    assert "signals.confidence" in report["affected"]["type_change"]
    assert "symbol_alerts.created_at" in report["affected"]["nullable_change"]


def test_empty_or_non_alembic_output_is_not_reported_as_clean_schema() -> None:
    report = classify_alembic_output("FAILED: connection refused")

    assert report["total_detected"] == 0
    assert report["actionable_detected"] == 0
    assert report["status"] == "no_detected_lines"


def test_migration_plan_keeps_high_risk_drift_out_of_automatic_fix() -> None:
    report = classify_alembic_output(
        "\n".join(
            [
                "INFO Detected type change from NUMERIC() to Float() on 'signals.confidence'",
                "INFO Detected NOT NULL on column 'brsapi_intraday_trades.gregorian_date'",
                "INFO Detected added index 'ix_intraday_symbol' on '(symbol,)'",
                "INFO Detected column comment 'fund_nav_history.nav_redemption'",
            ]
        )
    )

    plan = {item["category"]: item for item in build_migration_plan(report)}

    assert plan["type_change"]["action"] == "new_migration_after_data_contract"
    assert plan["nullable_change"]["action"] == "new_migration_after_null_scan"
    assert plan["index_added"]["action"] == "new_migration_after_lock_and_duplicate_preflight"
    assert plan["column_comment"]["action"] == "metadata_review_only"
