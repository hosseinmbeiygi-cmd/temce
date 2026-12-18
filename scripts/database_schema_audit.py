"""Read-only database/schema audit for the TEMCE data layer.

The command intentionally does not issue DDL, DML, ``ANALYZE`` or ``VACUUM``.
It compares both ORM metadata collections with the live PostgreSQL catalog and
records differences for review.  An unmanaged table is reported, never
treated as a deletion candidate.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

# Allow the documented direct invocation from the repository root (and from
# any working directory) to resolve the application packages consistently.
_PROJECT_ROOT = str(Path(__file__).resolve().parents[1])
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

_NON_INSTRUMENT_TABLES = frozenset(
    {
        "alembic_version",
        "instrument_master",
        "brsapi_daily_usage",
        "brsapi_index_values",
        "brsapi_raw_payloads",
        "brsapi_sync_log",
        "users",
        "tenants",
        "tenant_memberships",
        "audit_logs",
        "job_runs",
    }
)

_MARKET_TABLE_NAMES = frozenset(
    {
        "quotes",
        "trades",
        "orders",
        "options",
        "option_contracts",
        "option_snapshots",
        "option_trades",
        "open_interest_history",
        "volatility_surface",
        "daily_ohlcv",
        "daily_history",
        "intraday_trades",
        "orderbooks",
        "orderbook_snapshots",
        "orderbook_events",
        "market_ticks",
        "market_snapshots",
        "signals",
        "recommendations",
        "portfolio_positions",
        "paper_trades",
        "paper_positions",
        "paper_orders",
        "paper_signal_snapshots",
        "symbol_alerts",
        "symbol_assessment_snapshots",
        "stock_live_tape",
        "stock_order_book_l2",
        "stock_indicators_snapshot",
        "stock_quant_signals",
        "stock_monthly_sales_production",
        "stock_news_sentiment",
        "commodity_prices",
        "commodity_trades",
        "commodity_futures",
        "commodity_certificates",
        "commodity_funds",
        "commodity_options",
        "gold_currency_prices",
        "gold_snapshots",
        "gold_fund_nav",
        "gold_holdings",
        "gold_trades",
        "fund_holdings",
        "fund_nav_history",
        "fund_market_quotes_cache",
    }
)


def _normalise_schema(
    schema: Mapping[str, Iterable[str]],
) -> dict[str, set[str]]:
    return {str(table): {str(column) for column in columns} for table, columns in schema.items()}


def merge_database_table_names(
    *, inspector_tables: Iterable[str], catalog_tables: Iterable[str]
) -> list[str]:
    """Include partitioned/hypertable parents omitted by SQLAlchemy inspectors."""
    return sorted({str(name) for name in inspector_tables} | {str(name) for name in catalog_tables})


def build_schema_diff(
    *,
    orm_tables: Mapping[str, Iterable[str]],
    database_tables: Mapping[str, Iterable[str]],
) -> dict[str, Any]:
    """Compare table/column names without proposing destructive operations."""

    orm = _normalise_schema(orm_tables)
    database = _normalise_schema(database_tables)
    common = sorted(set(orm) & set(database))
    return {
        "orm_tables_missing_in_database": sorted(set(orm) - set(database)),
        "database_tables_unmanaged_by_orm": sorted(set(database) - set(orm)),
        "missing_database_columns": {
            table: sorted(orm[table] - database[table])
            for table in common
            if orm[table] - database[table]
        },
        "extra_database_columns": {
            table: sorted(database[table] - orm[table])
            for table in common
            if database[table] - orm[table]
        },
        "destructive_actions": [],
    }


def _is_instrument_data_table(table: str, columns: set[str]) -> bool:
    if table in _NON_INSTRUMENT_TABLES:
        return False
    if table.startswith("brsapi_"):
        return True
    if table in _MARKET_TABLE_NAMES:
        return True
    return bool({"symbol", "isin", "instrument_id", "underlying_symbol"} & columns)


def classify_instrument_scope(
    database_tables: Mapping[str, Iterable[str]],
) -> dict[str, Any]:
    """Identify market-data tables that need the canonical instrument key.

    This is a review classification, not an automatic schema mutation.  Tables
    such as raw payload, usage, audit and index aggregates are intentionally
    excluded because their rows do not represent one tradable instrument.
    """

    normalised = _normalise_schema(database_tables)
    required = sorted(
        table for table, columns in normalised.items() if _is_instrument_data_table(table, columns)
    )
    excluded = sorted(set(normalised) - set(required))
    with_key = sorted(table for table in required if "instrument_id" in normalised[table])
    missing = sorted(set(required) - set(with_key))
    return {
        "required_tables": required,
        "instrument_id_tables": with_key,
        "missing_instrument_id": missing,
        "excluded_tables": excluded,
        "policy": "review-only; no ALTER TABLE or backfill is performed",
    }


def classify_instrument_identity(
    *,
    database_tables: Mapping[str, Iterable[str]],
    foreign_keys: Mapping[str, Iterable[Mapping[str, Any]]],
) -> dict[str, Any]:
    """Report whether ``instrument_id`` points at legacy or canonical data.

    This is intentionally metadata-only.  It does not infer identity from a
    symbol, and it does not rewrite an existing ``instrument_id`` value.
    """

    normalised = _normalise_schema(database_tables)
    instrument_tables = {
        table for table, columns in normalised.items() if "instrument_id" in columns
    }
    canonical: set[str] = set()
    legacy: set[str] = set()
    for table in instrument_tables:
        for foreign_key in foreign_keys.get(table, ()):
            referred = str(foreign_key.get("referred_table") or "")
            if referred == "instrument_master":
                canonical.add(table)
            elif referred == "instruments":
                legacy.add(table)
    unconstrained = sorted(instrument_tables - canonical - legacy - {"instrument_master"})
    return {
        "canonical_table": "instrument_master",
        "legacy_table": "instruments",
        "canonical_fk_tables": sorted(canonical),
        "legacy_fk_tables": sorted(legacy),
        "unconstrained_instrument_id_tables": unconstrained,
        "policy": "review-only; mixed identity semantics must be mapped before backfill",
    }


def build_instrument_table_matrix(
    *,
    database_tables: Mapping[str, Iterable[str]],
    foreign_keys: Mapping[str, Iterable[Mapping[str, Any]]],
    row_estimates: Mapping[str, int | None] | None = None,
) -> list[dict[str, Any]]:
    """Return auditable per-table identity evidence without guessing a match.

    The matrix is deliberately descriptive.  A symbol or ISIN column is
    reported as available evidence, but it is never converted into an
    ``instrument_id`` here.  That conversion requires provider-backed
    identity evidence and an explicit, separately reviewed backfill.
    """

    normalised = _normalise_schema(database_tables)
    estimates = row_estimates or {}
    required = sorted(
        table for table, columns in normalised.items() if _is_instrument_data_table(table, columns)
    )
    matrix: list[dict[str, Any]] = []
    for table in required:
        columns = normalised[table]
        referred_tables = {
            str(foreign_key.get("referred_table") or "")
            for foreign_key in foreign_keys.get(table, ())
        }
        if "instrument_master" in referred_tables:
            identity_reference = "instrument_master"
        elif "instruments" in referred_tables:
            identity_reference = "legacy_instruments"
        else:
            identity_reference = "unconstrained"
        matrix.append(
            {
                "table": table,
                "required": True,
                "has_instrument_id": "instrument_id" in columns,
                "identity_reference": identity_reference,
                "has_symbol": "symbol" in columns,
                "has_isin": "isin" in columns,
                "row_estimate": estimates.get(table),
            }
        )
    return matrix


def build_unmanaged_table_inventory(
    *,
    orm_tables: Mapping[str, Iterable[str]],
    database_tables: Mapping[str, Iterable[str]],
    row_estimates: Mapping[str, int | None] | None = None,
) -> list[dict[str, Any]]:
    """Classify live tables absent from ORM metadata without proposing removal.

    ``reltuples`` is only a planner estimate. A value of zero is therefore
    labelled ``estimated_empty`` rather than treated as proof that a table is
    safe to delete; ``None`` explicitly means that no usable estimate exists.
    """

    estimates = row_estimates or {}
    unmanaged = sorted(set(database_tables) - set(orm_tables))
    normalised = _normalise_schema(database_tables)
    inventory: list[dict[str, Any]] = []
    for table in unmanaged:
        estimate = estimates.get(table)
        inventory.append(
            {
                "table": table,
                "row_estimate": estimate,
                "estimate_known": estimate is not None,
                "estimated_empty": estimate == 0,
                "instrument_data": _is_instrument_data_table(table, normalised[table]),
            }
        )
    return inventory


def _orm_schema() -> dict[str, set[str]]:
    from migrations.target_metadata import TARGET_METADATA

    return {
        table.name: {column.name for column in table.columns}
        for metadata in TARGET_METADATA
        for table in metadata.tables.values()
        if (table.schema or "public") == "public"
    }


def _inspect_database(sync_connection: Any) -> dict[str, Any]:
    inspector = inspect(sync_connection)
    catalog_tables = sync_connection.execute(
        text(
            """
            SELECT c.relname
            FROM pg_catalog.pg_class AS c
            JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public'
              AND c.relkind IN ('p', 'f')
            """
        )
    ).scalars().all()
    table_names = merge_database_table_names(
        inspector_tables=inspector.get_table_names(schema="public"),
        catalog_tables=catalog_tables,
    )
    tables = {
        table: {column["name"] for column in inspector.get_columns(table, schema="public")}
        for table in table_names
    }
    foreign_keys = {
        table: [
            {
                "columns": list(fk.get("constrained_columns") or []),
                "referred_table": fk.get("referred_table"),
                "referred_columns": list(fk.get("referred_columns") or []),
            }
            for fk in inspector.get_foreign_keys(table, schema="public")
        ]
        for table in table_names
    }
    view_names = sorted(inspector.get_view_names(schema="public"))
    view_columns = {
        view: {column["name"] for column in inspector.get_columns(view, schema="public")}
        for view in view_names
    }
    estimates = {
        str(row["table_name"]): (None if int(row["row_estimate"]) < 0 else int(row["row_estimate"]))
        for row in sync_connection.execute(
            text(
                """
                SELECT c.relname AS table_name, c.reltuples::bigint AS row_estimate
                FROM pg_catalog.pg_class AS c
                JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relkind = 'r'
                """
            )
        ).mappings()
    }
    identity = sync_connection.execute(
        text("SELECT current_database() AS database_name, current_user AS database_user")
    ).mappings().one()
    return {
        "database_identity": {
            "database_name": str(identity["database_name"]),
            "database_user": str(identity["database_user"]),
        },
        "tables": tables,
        "relations": {**tables, **view_columns},
        "foreign_keys": foreign_keys,
        "row_estimates": estimates,
        "views": sorted(inspector.get_view_names(schema="public")),
        "materialized_views": sorted(inspector.get_materialized_view_names(schema="public")),
    }


async def audit_database(database_url: str, output_path: str | Path | None = None) -> dict[str, Any]:
    """Run the live catalog audit using a read-only connection pattern."""

    # URL is accepted only as a connection input; it is never copied to the
    # report or printed, preventing credentials from entering an artifact.
    connect_url = database_url
    engine: AsyncEngine = create_async_engine(connect_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            database = await connection.run_sync(_inspect_database)
    finally:
        await engine.dispose()

    orm = _orm_schema()
    report: dict[str, Any] = {
        "read_only": True,
        # ORM models may intentionally map to a compatibility view (for
        # example daily_history/intraday_trades). Compare against all public
        # relations so a view is not falsely reported as a missing table.
        "schema": build_schema_diff(orm_tables=orm, database_tables=database["relations"]),
        "instrument_scope": classify_instrument_scope(database["tables"]),
        "instrument_identity": classify_instrument_identity(
            database_tables=database["tables"],
            foreign_keys=database["foreign_keys"],
        ),
        "instrument_table_matrix": build_instrument_table_matrix(
            database_tables=database["tables"],
            foreign_keys=database["foreign_keys"],
            row_estimates=database["row_estimates"],
        ),
        "unmanaged_table_inventory": build_unmanaged_table_inventory(
            orm_tables=orm,
            database_tables=database["tables"],
            row_estimates=database["row_estimates"],
        ),
        "database_identity": database["database_identity"],
        "orm_table_count": len(orm),
        "database_table_count": len(database["tables"]),
        "row_estimates": database["row_estimates"],
        "views": database["views"],
        "materialized_views": database["materialized_views"],
        "foreign_keys": database["foreign_keys"],
        "note": (
            "row_estimates are PostgreSQL catalog estimates and are not exact counts; "
            "no ANALYZE, DDL, DML, table deletion or backfill was executed."
        ),
    }
    if output_path is not None:
        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    return report


def main() -> int:
    from core.config import settings

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        default="artifacts/database_schema_audit_20261205.json",
        help="JSON report path (default: %(default)s)",
    )
    args = parser.parse_args()
    report = asyncio.run(audit_database(settings.database_url_async, args.output))
    print(
        json.dumps(
            {
                "output": str(args.output),
                "read_only": report["read_only"],
                "orm_table_count": report["orm_table_count"],
                "database_table_count": report["database_table_count"],
                "unmanaged_table_count": len(report["schema"]["database_tables_unmanaged_by_orm"]),
                "missing_instrument_id_count": len(report["instrument_scope"]["missing_instrument_id"]),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
