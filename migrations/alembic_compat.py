"""Small, dialect-aware helpers used only by the Alembic environment."""

from __future__ import annotations

from functools import wraps

from alembic.operations.base import Operations
from sqlalchemy import Connection, text

RUNTIME_TABLES_WITH_LEGACY_INSTANCES = frozenset(
    {
        "corporate_actions",
        "generation_batches",
        "open_interest_history",
        "option_contracts",
        "option_snapshots",
        "option_trades",
        "symbol_alerts",
        "symbol_assessment_snapshots",
        "symbol_relations",
        "volatility_surface",
    }
)

RUNTIME_COLUMNS_WITH_LEGACY_INSTANCES: dict[str, frozenset[str]] = {
    table: frozenset({"created_at"})
    for table in (
        "daily_adjust_factors",
        "decision_results",
        "fund_ingestion_runs",
        "fund_market_quotes_cache",
        "fund_portfolio_diffs",
        "fund_symbol_aliases",
    )
}


def rewrite_partitioned_intraday_unique_index(statement: str) -> str:
    """Make the legacy intraday identity index valid for a Timescale hypertable.

    ``brsapi_intraday_trades`` is partitioned by ``gregorian_date`` on the
    production-shaped PostgreSQL instance.  Timescale requires every unique
    index on a hypertable to include its partitioning column.  The source key
    already embeds the trade date, so adding that column preserves the
    identity semantics while making the DDL valid.  Keep this exact rewrite
    in the Alembic compatibility layer so the historical revision file stays
    immutable for databases where it may already have been applied.
    """

    legacy = (
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_brsapi_intraday_source_key "
        "ON brsapi_intraday_trades (source_key)"
    )
    replacement = (
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_brsapi_intraday_source_key "
        "ON brsapi_intraday_trades (source_key, gregorian_date)"
    )
    return replacement if statement.strip() == legacy else statement


def should_skip_existing_runtime_table_create(
    table_name: str,
    expected_columns: set[str],
    existing_columns: set[str],
) -> bool:
    """Return true only for a known table with a compatible legacy shape."""

    return (
        table_name in RUNTIME_TABLES_WITH_LEGACY_INSTANCES
        and expected_columns.issubset(existing_columns)
    )


def should_skip_existing_runtime_index_create(
    index_name: str,
    table_name: str,
    existing_index_names: set[str],
) -> bool:
    """Keep a pre-existing index from an additive runtime-table migration."""

    return (
        table_name in RUNTIME_TABLES_WITH_LEGACY_INSTANCES
        and index_name in existing_index_names
    )


def should_skip_existing_runtime_column_add(
    table_name: str,
    column_name: str,
    existing_column_names: set[str],
) -> bool:
    """Keep a known additive column when a legacy table already has it."""

    return (
        column_name in existing_column_names
        and column_name in RUNTIME_COLUMNS_WITH_LEGACY_INSTANCES.get(table_name, ())
    )


def install_existing_runtime_table_create_compat() -> None:
    """Skip only compatible duplicate creates from the additive 0154 revision.

    Some private databases already contain these runtime tables while their
    Alembic marker is still at 0140.  The historical migration must remain
    immutable, so the online runner skips a create only after checking the
    existing relation and every expected column.  A partial/incompatible
    relation is deliberately not skipped and fails loudly.
    """

    current = Operations.create_table
    if getattr(current, "_temce_existing_runtime_table_compat", False):
        return

    @wraps(current)
    def create_table(self: Operations, table_name: str, *columns, **kwargs):
        if table_name in RUNTIME_TABLES_WITH_LEGACY_INSTANCES:
            bind = self.get_bind()
            if getattr(bind.dialect, "name", None) == "postgresql":
                relation = bind.execute(
                    text(
                        "SELECT c.relkind::text "
                        "FROM pg_catalog.pg_class AS c "
                        "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'public' AND c.relname = :table_name"
                    ),
                    {"table_name": table_name},
                ).scalar_one_or_none()
                if relation == "r":
                    existing = {
                        row[0]
                        for row in bind.execute(
                            text(
                                "SELECT column_name FROM information_schema.columns "
                                "WHERE table_schema = 'public' AND table_name = :table_name"
                            ),
                            {"table_name": table_name},
                        )
                    }
                    expected = {
                        column.name
                        for column in columns
                        if getattr(column, "name", None)
                        and getattr(column, "type", None) is not None
                    }
                    if should_skip_existing_runtime_table_create(
                        table_name, expected, existing
                    ):
                        return None
        return current(self, table_name, *columns, **kwargs)

    create_table._temce_existing_runtime_table_compat = True  # type: ignore[attr-defined]
    Operations.create_table = create_table  # type: ignore[method-assign]


def install_existing_runtime_index_create_compat() -> None:
    """Keep same-named runtime indexes without issuing any drop/replace DDL."""

    current = Operations.create_index
    if getattr(current, "_temce_existing_runtime_index_compat", False):
        return

    @wraps(current)
    def create_index(
        self: Operations,
        index_name: str,
        table_name: str,
        columns,
        **kwargs,
    ):
        bind = self.get_bind()
        if (
            table_name
            and index_name
            and getattr(bind.dialect, "name", None) == "postgresql"
            and table_name in RUNTIME_TABLES_WITH_LEGACY_INSTANCES
        ):
            existing = {
                row[0]
                for row in bind.execute(
                    text(
                        "SELECT c.relname "
                        "FROM pg_catalog.pg_class AS c "
                        "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'public' AND c.relkind = 'i'"
                    )
                )
            }
            if should_skip_existing_runtime_index_create(
                index_name, table_name, existing
            ):
                return None
        return current(self, index_name, table_name, columns, **kwargs)

    create_index._temce_existing_runtime_index_compat = True  # type: ignore[attr-defined]
    Operations.create_index = create_index  # type: ignore[method-assign]


def install_existing_runtime_column_add_compat() -> None:
    """Skip only known duplicate ``created_at`` additions from 0154."""

    current = Operations.add_column
    if getattr(current, "_temce_existing_runtime_column_compat", False):
        return

    @wraps(current)
    def add_column(self: Operations, table_name: str, column, **kwargs):
        bind = self.get_bind()
        column_name = getattr(column, "name", None)
        if (
            getattr(bind.dialect, "name", None) == "postgresql"
            and table_name in RUNTIME_COLUMNS_WITH_LEGACY_INSTANCES
            and column_name in RUNTIME_COLUMNS_WITH_LEGACY_INSTANCES[table_name]
        ):
            existing = {
                row[0]
                for row in bind.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = :table_name"
                    ),
                    {"table_name": table_name},
                )
            }
            if should_skip_existing_runtime_column_add(
                table_name, column_name, existing
            ):
                return None
        return current(self, table_name, column, **kwargs)

    add_column._temce_existing_runtime_column_compat = True  # type: ignore[attr-defined]
    Operations.add_column = add_column  # type: ignore[method-assign]


def ensure_alembic_version_width(connection: Connection) -> None:
    """Create the revision table and widen it where the dialect supports it.

    PostgreSQL needs the widening because this repository contains revision IDs
    longer than Alembic's default ``VARCHAR(32)``.  SQLite has no portable
    ``ALTER COLUMN TYPE`` syntax; the table is created with the final width and
    the ALTER is intentionally skipped for the local migration probe.
    """

    connection.execute(
        text(
            "CREATE TABLE IF NOT EXISTS alembic_version ("
            "version_num VARCHAR(255) NOT NULL PRIMARY KEY)"
        )
    )
    if connection.dialect.name != "sqlite":
        connection.execute(
            text("ALTER TABLE alembic_version ALTER COLUMN version_num TYPE VARCHAR(255)")
        )

