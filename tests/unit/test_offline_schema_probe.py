from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.operations.base import Operations

from migrations.offline_schema_probe import (
    OfflineSchemaProbe,
    install_legacy_execute_compat,
    normalize_schema_only_execute_args,
)


def test_probe_returns_empty_schema_results_without_database() -> None:
    result = OfflineSchemaProbe().execute("SELECT 1")

    assert result.scalar() is None
    assert result.fetchone() is None
    assert result.fetchall() == []
    assert result.one_or_none() is None


def test_probe_supports_sqlalchemy_inspection_without_database() -> None:
    from migrations.offline_schema_probe import install_schema_only_inspection_compat

    install_schema_only_inspection_compat()
    inspector = sa.inspect(OfflineSchemaProbe())

    assert inspector.get_table_names() == []


def test_schema_only_alembic_head_renders_without_database() -> None:
    project_root = Path(__file__).resolve().parents[2]
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "-x", "schema_only=1", "upgrade", "head", "--sql"],
        cwd=project_root,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )

    assert result.returncode == 0, result.stderr[-4000:] + result.stdout[-4000:]
    assert "-- WARNING: schema-only offline rendering" in result.stdout
    assert "UPDATE alembic_version SET version_num='0153'" in result.stdout
    assert result.stdout.rstrip().endswith("COMMIT;")


def test_probe_rejects_extension_creation_in_schema_only_mode() -> None:
    with pytest.raises(RuntimeError, match="schema-only offline"):
        OfflineSchemaProbe().execute("CREATE EXTENSION IF NOT EXISTS timescaledb")


def test_schema_only_execute_args_bind_legacy_positional_parameters() -> None:
    statement = sa.text("COMMENT ON COLUMN demo.value IS :comment")

    normalized, options = normalize_schema_only_execute_args(
        statement,
        ({"comment": "marker"},),
        None,
    )

    assert options is None
    assert normalized._bindparams["comment"].value == "marker"


def test_schema_only_execute_args_reject_multiple_positional_parameters() -> None:
    with pytest.raises(TypeError, match="one positional parameter mapping"):
        normalize_schema_only_execute_args(sa.text("SELECT 1"), ({}, {}), None)


def test_legacy_execute_compat_binds_mapping_for_alembic(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: dict[str, object] = {}

    def original(
        _self: Operations,
        sqltext: object,
        *,
        execution_options: dict[str, object] | None = None,
    ) -> None:
        calls["sqltext"] = sqltext
        calls["execution_options"] = execution_options

    monkeypatch.setattr(Operations, "execute", original)
    install_legacy_execute_compat()

    operation = object.__new__(Operations)
    operation.execute(sa.text("COMMENT ON COLUMN demo.value IS :comment"), {"comment": "marker"})

    assert calls["execution_options"] is None
    statement = calls["sqltext"]
    assert isinstance(statement, sa.sql.elements.TextClause)
    assert statement._bindparams["comment"].value == "marker"
