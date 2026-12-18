"""Migration contract for fail-closed signal outcome evaluation."""

from pathlib import Path


def test_quote_execution_provenance_migration_is_additive() -> None:
    path = Path(__file__).resolve().parents[2] / "migrations/versions/0178_quote_execution_provenance.py"
    source = path.read_text(encoding="utf-8")
    assert 'revision = "0178_quote_execution_provenance"' in source
    assert 'down_revision = "0177_proposal_tenant_scope"' in source
    assert "ALTER TABLE quotes ADD COLUMN IF NOT EXISTS market_state" in source
    assert "ALTER TABLE quotes ADD COLUMN IF NOT EXISTS execution_status" in source
    assert "ALTER TABLE quotes ADD COLUMN IF NOT EXISTS execution_status_source" in source
    assert "DROP TABLE" not in source.upper()


def test_quote_execution_source_time_migration_is_additive() -> None:
    path = Path(__file__).resolve().parents[2] / "migrations/versions/0179_quote_execution_source_time.py"
    source = path.read_text(encoding="utf-8")
    assert 'revision = "0179_quote_execution_source_time"' in source
    assert 'down_revision = "0178_quote_execution_provenance"' in source
    assert "ALTER TABLE quotes ADD COLUMN IF NOT EXISTS execution_status_at" in source
    assert "DROP TABLE" not in source.upper()
