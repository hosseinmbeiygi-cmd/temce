from __future__ import annotations

from pathlib import Path

MIGRATION = Path(__file__).parents[2] / "migrations" / "versions" / "0171_job_run_owner_scope.py"


def test_job_run_scope_migration_is_additive_and_nullable() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert 'revision = "0171_job_run_owner_scope"' in source
    assert 'down_revision = "0170"' in source
    assert "owner_id" in source
    assert "tenant_id" in source
    assert "nullable=True" in source
    assert "DROP TABLE" not in source.upper()
