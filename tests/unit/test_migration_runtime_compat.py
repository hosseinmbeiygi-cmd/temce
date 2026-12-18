"""Regression tests for the migration runner's local-database compatibility."""

from sqlalchemy import create_engine, inspect

from migrations.alembic_compat import ensure_alembic_version_width


def test_alembic_version_width_setup_is_supported_by_sqlite_probe() -> None:
    engine = create_engine("sqlite:///:memory:")

    with engine.begin() as connection:
        ensure_alembic_version_width(connection)

    columns = {column["name"]: column for column in inspect(engine).get_columns("alembic_version")}
    assert columns["version_num"]["type"].length == 255

