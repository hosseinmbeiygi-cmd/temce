"""Regression coverage for PostgreSQL-safe entitlement migration SQL."""

import importlib.util
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


def _migration_module():
    path = Path(__file__).parents[2] / "migrations" / "versions" / "0141_user_scoped_entitlement_grants.py"
    spec = importlib.util.spec_from_file_location("migration_0141", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_entitlement_comment_statement_is_a_postgresql_literal() -> None:
    migration = _migration_module()

    statement = migration._comment_statement(migration._MARKER)

    assert isinstance(statement, sa.sql.elements.TextClause)
    assert statement._bindparams == {}
    compiled = statement.compile(dialect=postgresql.dialect())
    assert "COMMENT ON COLUMN" in compiled.string
    assert "IS '" in compiled.string
