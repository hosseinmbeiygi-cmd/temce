"""Read-only preflight for validating BrsApi links to ``instrument_master``.

This command never creates, alters, validates, backfills, or deletes anything.
It only counts NULL, exact-match, and orphan ``instrument_id`` values so an
operator can review the result before running ``VALIDATE CONSTRAINT``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import inspect, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

CANONICAL_BRSAPI_TABLES = (
    "brsapi_candlesticks",
    "brsapi_codal_announcements",
    "brsapi_codal_attachments",
    "brsapi_commodity_prices",
    "brsapi_crypto_daily_history",
    "brsapi_crypto_prices",
    "brsapi_currency_24h",
    "brsapi_currency_prices",
    "brsapi_gold_24h",
    "brsapi_gold_coin_history",
    "brsapi_gold_coin_prices",
    "brsapi_gold_currency_pro_daily_history",
    "brsapi_gold_currency_pro_history_24h",
    "brsapi_gold_currency_pro_prices",
    "brsapi_historical_daily",
    "brsapi_historical_real_legal",
    "brsapi_ime_certificates",
    "brsapi_ime_funds",
    "brsapi_ime_futures",
    "brsapi_ime_options",
    "brsapi_ime_physical_trades",
    "brsapi_index_values",
    "brsapi_intraday_trades",
    "brsapi_nav_records",
    "brsapi_option_snapshots",
    "brsapi_shareholder_records",
    "brsapi_symbol_details",
    "brsapi_symbol_snapshots",
)
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def quote_identifier(value: str) -> str:
    """Quote a catalog identifier after rejecting injection-shaped input."""

    if not _IDENTIFIER_RE.fullmatch(value):
        raise ValueError(f"unsafe SQL identifier: {value!r}")
    return f'"{value}"'


def summarize_link_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate exact-link counts without changing their meaning."""

    null_links = sum(int(row.get("null_count", 0) or 0) for row in rows)
    matched_links = sum(int(row.get("matched_count", 0) or 0) for row in rows)
    orphan_links = sum(int(row.get("orphan_count", 0) or 0) for row in rows)
    tables_unchecked = sum(1 for row in rows if row.get("status", "ok") != "ok")
    return {
        "tables_checked": len(rows),
        "tables_unchecked": tables_unchecked,
        "null_links": null_links,
        "matched_links": matched_links,
        "orphan_links": orphan_links,
        "ready_for_validation": orphan_links == 0 and tables_unchecked == 0,
    }


def summarize_chunk_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize per-chunk counts without treating skipped chunks as safe."""

    null_links = sum(int(row.get("null_count", 0) or 0) for row in rows)
    matched_links = sum(int(row.get("matched_count", 0) or 0) for row in rows)
    orphan_links = sum(int(row.get("orphan_count", 0) or 0) for row in rows)
    chunks_unchecked = sum(1 for row in rows if row.get("status", "ok") != "ok")
    return {
        "chunks_checked": len(rows),
        "chunks_unchecked": chunks_unchecked,
        "null_links": null_links,
        "matched_links": matched_links,
        "orphan_links": orphan_links,
        "ready_for_validation": orphan_links == 0 and chunks_unchecked == 0,
    }


def _inspect_timescale_chunks(
    connection, table: str, statement_timeout_ms: int
) -> dict[str, Any] | None:
    """Count a timed-out hypertable one chunk at a time, read-only.

    ``None`` means Timescale metadata was unavailable or the table was not a
    hypertable. A partial chunk result is explicitly not ready for validation.
    """

    try:
        chunk_result = connection.execute(
            text(
                """
                SELECT chunk_schema, chunk_name, range_start::text, range_end::text
                FROM timescaledb_information.chunks
                WHERE hypertable_schema = 'public'
                  AND hypertable_name = :table_name
                ORDER BY range_start
                """
            ),
            {"table_name": table},
        )
        chunks = [dict(row) for row in chunk_result.mappings().all()]
    except SQLAlchemyError:
        connection.rollback()
        return None

    if not chunks:
        return None

    chunk_rows: list[dict[str, Any]] = []
    for chunk in chunks:
        chunk_schema = quote_identifier(str(chunk["chunk_schema"]))
        chunk_name = quote_identifier(str(chunk["chunk_name"]))
        try:
            connection.execute(
                text(f"SET LOCAL statement_timeout = {int(statement_timeout_ms)}")
            )
            result = connection.execute(
                text(
                    f"""
                    SELECT
                        count(*) FILTER (WHERE t.instrument_id IS NULL) AS null_count,
                        count(*) FILTER (
                            WHERE t.instrument_id IS NOT NULL AND m.id IS NOT NULL
                        ) AS matched_count,
                        count(*) FILTER (
                            WHERE t.instrument_id IS NOT NULL AND m.id IS NULL
                        ) AS orphan_count
                    FROM {chunk_schema}.{chunk_name} AS t
                    LEFT JOIN public."instrument_master" AS m
                        ON m.id = t.instrument_id
                    """
                )
            ).mappings().one()
        except SQLAlchemyError as exc:
            connection.rollback()
            chunk_rows.append(
                {
                    "chunk": str(chunk["chunk_name"]),
                    "range_start": chunk.get("range_start"),
                    "range_end": chunk.get("range_end"),
                    "status": "query_error",
                    "error_type": type(exc).__name__,
                    "null_count": None,
                    "matched_count": None,
                    "orphan_count": None,
                }
            )
            continue
        chunk_rows.append(
            {
                "chunk": str(chunk["chunk_name"]),
                "range_start": chunk.get("range_start"),
                "range_end": chunk.get("range_end"),
                "status": "ok",
                "null_count": int(result["null_count"] or 0),
                "matched_count": int(result["matched_count"] or 0),
                "orphan_count": int(result["orphan_count"] or 0),
            }
        )

    summary = summarize_chunk_rows(chunk_rows)
    return {
        "table": table,
        "status": "ok" if summary["chunks_unchecked"] == 0 else "chunk_query_error",
        "collection_method": "timescaledb_chunks",
        "chunk_count": len(chunk_rows),
        "chunks_unchecked": summary["chunks_unchecked"],
        "null_count": summary["null_links"],
        "matched_count": summary["matched_links"],
        "orphan_count": summary["orphan_links"],
        "chunks": chunk_rows,
    }


def _inspect_readiness(connection, statement_timeout_ms: int = 5_000) -> dict[str, Any]:
    if statement_timeout_ms < 1:
        raise ValueError("statement_timeout_ms must be positive")
    inspector = inspect(connection)
    tables = set(inspector.get_table_names(schema="public"))
    identity = connection.execute(
        text("SELECT current_database() AS database_name, current_user AS database_user")
    ).mappings().one()
    if "instrument_master" not in tables:
        return {
            "database_identity": dict(identity),
            "read_only": True,
            "status": "blocked_missing_instrument_master",
            "tables": [],
            "summary": summarize_link_rows([]) | {"ready_for_validation": False},
        }

    rows: list[dict[str, Any]] = []
    for table in CANONICAL_BRSAPI_TABLES:
        if table not in tables:
            continue
        try:
            columns = {
                column["name"]
                for column in inspector.get_columns(table, schema="public")
            }
            if "instrument_id" not in columns:
                continue
            table_sql = quote_identifier(table)
            # The timeout is session-local to this disposable, read-only audit
            # connection. A slow table is reported as unchecked, not retried
            # indefinitely and not treated as safe for validation.
            connection.execute(
                text(f"SET LOCAL statement_timeout = {int(statement_timeout_ms)}")
            )
            result = connection.execute(
                text(
                    f"""
                    SELECT
                        count(*) FILTER (WHERE t.instrument_id IS NULL) AS null_count,
                        count(*) FILTER (
                            WHERE t.instrument_id IS NOT NULL AND m.id IS NOT NULL
                        ) AS matched_count,
                        count(*) FILTER (
                            WHERE t.instrument_id IS NOT NULL AND m.id IS NULL
                        ) AS orphan_count
                    FROM public.{table_sql} AS t
                    LEFT JOIN public."instrument_master" AS m
                        ON m.id = t.instrument_id
                    """
                )
            ).mappings().one()
        except SQLAlchemyError as exc:
            # PostgreSQL aborts a transaction after statement_timeout; rollback
            # only this read-only transaction before inspecting the next table.
            connection.rollback()
            chunked = _inspect_timescale_chunks(
                connection, table, statement_timeout_ms
            )
            if chunked is not None:
                rows.append(chunked)
                continue
            rows.append(
                {
                    "table": table,
                    "status": "query_error",
                    "error_type": type(exc).__name__,
                    "null_count": None,
                    "matched_count": None,
                    "orphan_count": None,
                }
            )
            continue
        rows.append(
            {
                "table": table,
                "status": "ok",
                "null_count": int(result["null_count"] or 0),
                "matched_count": int(result["matched_count"] or 0),
                "orphan_count": int(result["orphan_count"] or 0),
            }
        )

    return {
        "database_identity": dict(identity),
        "read_only": True,
        "status": "ok",
        "tables": rows,
        "summary": summarize_link_rows(rows),
        "note": (
            "Counts only; no DDL, DML, backfill, constraint validation, or cleanup "
            "was executed."
        ),
    }


async def audit_readiness(
    database_url: str,
    output_path: str | Path | None = None,
    statement_timeout_ms: int = 5_000,
) -> dict[str, Any]:
    engine: AsyncEngine = create_async_engine(database_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            report = await connection.run_sync(
                _inspect_readiness, statement_timeout_ms
            )
    finally:
        await engine.dispose()
    if output_path is not None:
        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def main() -> int:
    from core.config import settings

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        default="artifacts/instrument_master_fk_readiness_20261207.json",
    )
    parser.add_argument(
        "--timeout-ms",
        type=int,
        default=5_000,
        help="Per-table read-only query timeout; timed-out tables remain unchecked.",
    )
    args = parser.parse_args()
    report = asyncio.run(
        audit_readiness(
            settings.database_url_async,
            args.output,
            statement_timeout_ms=args.timeout_ms,
        )
    )
    print(
        json.dumps(
            {
                "output": args.output,
                "read_only": report["read_only"],
                "status": report["status"],
                "summary": report["summary"],
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
