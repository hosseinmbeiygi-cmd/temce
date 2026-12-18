from __future__ import annotations

from pathlib import Path

from models.fund import FundModel

MIGRATION = (
    Path(__file__).parents[2]
    / "migrations"
    / "versions"
    / "0180_fund_instrument_master_scope.py"
)


def test_fund_rows_carry_the_canonical_instrument_key() -> None:
    column = FundModel.__table__.columns["instrument_id"]

    assert column.nullable is True
    assert str(column.type) == "VARCHAR(50)"


def test_fund_instrument_scope_migration_is_additive_and_never_guesses_identity() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert 'revision = "0180_fund_instrument_master_scope"' in source
    assert 'down_revision = "0179_quote_execution_source_time"' in source
    assert "ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50)" in source
    assert "REFERENCES instrument_master(id)" in source
    assert "UPDATE funds" not in source.upper()
    assert "DROP TABLE" not in source.upper()

