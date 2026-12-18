"""Explicit probe and legacy Alembic compatibility helpers.

This is not a database connection and must never be used for an online
migration.  It exists only for legacy revisions that inspect the database via
``op.get_bind()`` while Alembic is rendering SQL offline.
"""

from __future__ import annotations

from collections.abc import Iterator
from functools import wraps
from types import SimpleNamespace
from typing import Any

from alembic.operations.base import Operations
from sqlalchemy.inspection import _inspects
from sqlalchemy.sql.elements import TextClause

from migrations.alembic_compat import rewrite_partitioned_intraday_unique_index


def normalize_schema_only_execute_args(
    sqltext: Any,
    positional: tuple[Any, ...],
    execution_options: dict[str, Any] | None,
) -> tuple[Any, dict[str, Any] | None]:
    """Normalize a legacy ``op.execute(text, params)`` call.

    The caller controls when the compatibility is installed; normal
    application/runtime SQL execution is never changed.
    """
    if not positional:
        return sqltext, execution_options
    if len(positional) != 1 or not isinstance(positional[0], dict):
        raise TypeError("schema-only execute accepts one positional parameter mapping")
    if isinstance(sqltext, TextClause):
        sqltext = sqltext.bindparams(**positional[0])
    return sqltext, execution_options


def install_legacy_execute_compat() -> None:
    """Accept legacy positional bind mappings during Alembic migrations only."""
    current = Operations.execute
    if getattr(current, "_temce_legacy_execute_compat", False):
        return

    @wraps(current)
    def execute(
        self: Operations,
        sqltext: Any,
        *positional: Any,
        execution_options: dict[str, Any] | None = None,
    ) -> None:
        normalized, options = normalize_schema_only_execute_args(
            sqltext, positional, execution_options
        )
        if isinstance(normalized, TextClause):
            rewritten = rewrite_partitioned_intraday_unique_index(str(normalized))
            if rewritten != str(normalized):
                normalized = TextClause(rewritten)
        elif isinstance(normalized, str):
            normalized = rewrite_partitioned_intraday_unique_index(normalized)
        return current(self, normalized, execution_options=options)

    execute._temce_legacy_execute_compat = True  # type: ignore[attr-defined]
    Operations.execute = execute  # type: ignore[method-assign]


def install_schema_only_execute_compat() -> None:
    """Backward-compatible name for the explicit offline renderer."""
    install_legacy_execute_compat()


class OfflineProbeResult:
    """Empty result object covering the read methods used by old revisions."""

    def __init__(self, *, scalar_value: Any = None, row: Any = None) -> None:
        self._scalar_value = scalar_value
        self._row = row

    rowcount = 0

    def scalar(self) -> Any:
        return self._scalar_value

    def scalar_one_or_none(self) -> None:
        return None

    def fetchone(self) -> None:
        return None

    def fetchall(self) -> list[Any]:
        return []

    def all(self) -> list[Any]:
        return []

    def first(self) -> None:
        return None

    def one_or_none(self) -> None:
        return self._row

    def one(self) -> Any:
        return self._row or SimpleNamespace(
            total=0,
            nulls=0,
            blanks=0,
            off_contract=0,
            non_integer=0,
            out_of_range=0,
        )

    def scalars(self) -> OfflineProbeResult:
        return self

    def __iter__(self) -> Iterator[Any]:
        return iter(())


class OfflineSchemaProbe:
    """Minimal read-only stand-in for schema introspection during SQL rendering."""

    def execute(self, statement: Any, *_args: Any, **_kwargs: Any) -> OfflineProbeResult:
        sql = str(statement).upper()
        if "CREATE EXTENSION" in sql:
            raise RuntimeError("schema-only offline probe cannot create an extension")
        # 0133/0139 are deliberately data-conservative online migrations. In
        # schema-only mode, supply the known legacy types and an empty, clean
        # dataset so their validation branches render DDL without inventing
        # rows or values.
        if "FORMAT_TYPE" in sql:
            params = _args[0] if _args and isinstance(_args[0], dict) else _kwargs
            column = str(params.get("col", "")).lower()
            legacy_type = "character varying(20)" if column == "sector_id" else "character varying(30)"
            return OfflineProbeResult(scalar_value=legacy_type)
        return OfflineProbeResult()

    def begin_nested(self) -> _OfflineTransaction:
        return _OfflineTransaction()


class _OfflineTransaction:
    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None


class OfflineSchemaInspector:
    """Empty inspector used only by the explicit schema-only renderer.

    Legacy revisions ask SQLAlchemy whether tables/columns already exist before
    emitting additive DDL.  There is no database in offline mode, so the
    conservative answer is always "not present"; the rendered SQL remains a
    review artifact and is never applied by this probe.
    """

    def get_table_names(self, schema: str | None = None, **_kwargs: Any) -> list[str]:
        return []

    def get_columns(self, table_name: str, schema: str | None = None, **_kwargs: Any) -> list[dict[str, Any]]:
        return []

    def get_indexes(self, table_name: str, schema: str | None = None, **_kwargs: Any) -> list[dict[str, Any]]:
        return []


_schema_only_inspection_installed = False


def install_schema_only_inspection_compat() -> None:
    """Teach ``sqlalchemy.inspect`` how to inspect the explicit offline probe."""

    global _schema_only_inspection_installed
    if _schema_only_inspection_installed:
        return

    @_inspects(OfflineSchemaProbe)
    def _inspect_offline_probe(_subject: OfflineSchemaProbe) -> OfflineSchemaInspector:
        return OfflineSchemaInspector()

    _schema_only_inspection_installed = True
