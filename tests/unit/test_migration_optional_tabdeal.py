"""Regression tests for optional Tabdeal tables in the migration chain."""

from pathlib import Path


ROOT = Path(__file__).parents[2]


def _migration(name: str) -> str:
    return (ROOT / "migrations" / "versions" / name).read_text(encoding="utf-8")


def test_0169_does_not_fail_when_tabdeal_tables_are_absent() -> None:
    source = _migration("0169_tabdeal_owner_scope.py")

    assert "ALTER TABLE IF EXISTS" in source
    assert "CREATE INDEX IF NOT EXISTS" in source
    assert "to_regclass" in source
    assert "EXECUTE 'CREATE INDEX" in source
    assert "DROP TABLE" not in source.upper()


def test_0192_does_not_create_indexes_for_absent_tabdeal_tables() -> None:
    source = _migration("0192_tabdeal_tenant_scope.py")

    assert "ALTER TABLE IF EXISTS" in source
    assert "to_regclass" in source
    assert "CREATE INDEX IF NOT EXISTS" in source
    assert "EXECUTE 'CREATE INDEX" in source
    assert "DROP TABLE" not in source.upper()
