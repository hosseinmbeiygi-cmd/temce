from __future__ import annotations

from pathlib import Path


MIGRATION = Path(__file__).resolve().parents[2] / "migrations" / "versions" / "0198_safe_brsapi_indexes.py"


def test_safe_brsapi_drift_migration_is_incremental_and_chained() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert 'revision = "0198_safe_brsapi_indexes"' in source
    assert 'down_revision = "0197_safe_token_and_mapping_uniqueness"' in source
    assert "CREATE INDEX IF NOT EXISTS" in source
    assert "ADD CONSTRAINT" in source
    assert "DROP TABLE" not in source
    assert "DELETE FROM" not in source


def test_unique_guards_check_duplicates_before_ddl() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert "GROUP BY" in source
    assert "HAVING count(*) > 1" in source
    assert "uq_candle_symbol_date_time_type" in source
    assert "uq_gold_coin_hist_sym_date" in source
    assert "uq_pro_daily_sym_date" in source


def test_live_ingestion_attempt_fails_fast_on_lock_or_scan_pressure() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert "SET LOCAL lock_timeout = '2s'" in source
    assert "SET LOCAL statement_timeout = '30s'" in source
