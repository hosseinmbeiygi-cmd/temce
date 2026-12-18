"""Read-only reconciliation report for Codal ``instrument_id`` values.

The command classifies existing Codal rows against the canonical
``instrument_master`` table.  It never writes, backfills, validates a
constraint, or deletes a row; the output is only an operator aid for a future
explicitly reviewed migration.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import defaultdict
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool


def _value(value: Any) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip()
    return normalized or None


def build_unique_symbol_repair_candidates(
    *,
    records: Iterable[Mapping[str, Any]],
    master_rows: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Build a review-only preview for orphan rows with one symbol match.

    The function deliberately excludes canonical rows, NULL current links, and
    rows with any provider-ID candidate. It never writes or chooses by name.
    """

    canonical_ids: set[str] = set()
    by_provider_id: dict[str, set[str]] = defaultdict(set)
    by_symbol: dict[str, set[str]] = defaultdict(set)
    for master in master_rows:
        canonical_id = _value(master.get("id"))
        symbol = _value(master.get("l18"))
        provider_id = _value(master.get("brsapi_id"))
        if not canonical_id or not symbol:
            continue
        canonical_ids.add(canonical_id)
        by_symbol[symbol].add(canonical_id)
        by_provider_id[canonical_id].add(canonical_id)
        if provider_id:
            by_provider_id[provider_id].add(canonical_id)

    candidates: list[dict[str, Any]] = []
    for record in records:
        current_id = _value(record.get("instrument_id"))
        if not current_id or current_id in canonical_ids:
            continue
        provider_id = _value(record.get("ins_id"))
        if provider_id and by_provider_id.get(provider_id):
            continue
        symbol = _value(record.get("symbol"))
        symbol_candidates = by_symbol.get(symbol, set()) if symbol else set()
        if len(symbol_candidates) != 1:
            continue
        candidates.append(
            {
                "row_id": record.get("id"),
                "current_instrument_id": current_id,
                "symbol": symbol,
                "candidate_instrument_id": next(iter(symbol_candidates)),
                "match_type": "unique_symbol",
            }
        )
    return sorted(candidates, key=lambda row: str(row["row_id"]))


def summarize_reconciliation(
    *,
    records: Iterable[Mapping[str, Any]],
    master_rows: Iterable[Mapping[str, Any]],
) -> dict[str, int]:
    """Classify rows without selecting a repair target by guesswork."""

    canonical_ids: set[str] = set()
    by_provider_id: dict[str, set[str]] = defaultdict(set)
    by_symbol: dict[str, set[str]] = defaultdict(set)
    for master in master_rows:
        canonical_id = _value(master.get("id"))
        symbol = _value(master.get("l18"))
        provider_id = _value(master.get("brsapi_id"))
        if not canonical_id or not symbol:
            continue
        canonical_ids.add(canonical_id)
        by_symbol[symbol].add(canonical_id)
        by_provider_id[canonical_id].add(canonical_id)
        if provider_id:
            by_provider_id[provider_id].add(canonical_id)

    summary = {
        "rows_examined": 0,
        "already_canonical": 0,
        "orphan_existing": 0,
        "exact_provider_candidates": 0,
        "unique_symbol_candidates": 0,
        "ambiguous_symbol_rows": 0,
        "unresolved_rows": 0,
        "repairable_rows": 0,
    }
    for record in records:
        summary["rows_examined"] += 1
        current_id = _value(record.get("instrument_id"))
        if current_id in canonical_ids:
            summary["already_canonical"] += 1
            continue
        if current_id:
            summary["orphan_existing"] += 1

        provider_id = _value(record.get("ins_id"))
        provider_candidates = by_provider_id.get(provider_id, set()) if provider_id else set()
        if len(provider_candidates) == 1:
            summary["exact_provider_candidates"] += 1
            continue

        symbol = _value(record.get("symbol"))
        symbol_candidates = by_symbol.get(symbol, set()) if symbol else set()
        if len(symbol_candidates) == 1:
            summary["unique_symbol_candidates"] += 1
        elif len(symbol_candidates) > 1:
            summary["ambiguous_symbol_rows"] += 1
        else:
            summary["unresolved_rows"] += 1

    summary["repairable_rows"] = (
        summary["exact_provider_candidates"] + summary["unique_symbol_candidates"]
    )
    return summary


def _set_timeout(connection, timeout_ms: int) -> None:
    if timeout_ms < 1:
        raise ValueError("timeout_ms must be positive")
    connection.execute(text(f"SET LOCAL statement_timeout = {int(timeout_ms)}"))


def _run_read_only_reconciliation(
    connection,
    timeout_ms: int,
    batch_size: int = 5_000,
) -> dict[str, Any]:
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    identity = connection.execute(
        text("SELECT current_database() AS database_name, current_user AS database_user")
    ).mappings().one()
    try:
        _set_timeout(connection, timeout_ms)
        master_rows = connection.execute(
            text("SELECT id, l18, brsapi_id FROM public.instrument_master")
        ).mappings().all()
        codal_rows: list[Mapping[str, Any]] = []
        last_id = 0
        while True:
            _set_timeout(connection, timeout_ms)
            batch = connection.execute(
                text(
                    "SELECT id, instrument_id, ins_id, symbol "
                    "FROM public.brsapi_codal_announcements "
                    "WHERE id > :last_id ORDER BY id ASC LIMIT :batch_size"
                ),
                {"last_id": last_id, "batch_size": batch_size},
            ).mappings().all()
            if not batch:
                break
            codal_rows.extend(batch)
            last_id = int(batch[-1]["id"])
    except SQLAlchemyError as exc:
        connection.rollback()
        return {
            "database_identity": dict(identity),
            "read_only": True,
            "status": "blocked_query_error",
            "error_type": type(exc).__name__,
            "summary": None,
        }

    repair_candidates = build_unique_symbol_repair_candidates(
        records=codal_rows,
        master_rows=master_rows,
    )
    return {
        "database_identity": dict(identity),
        "read_only": True,
        "status": "ok",
        "summary": summarize_reconciliation(
            records=codal_rows,
            master_rows=master_rows,
        ),
        "repair_preview": {
            "apply": False,
            "candidate_count": len(repair_candidates),
            "candidates": repair_candidates,
        },
        "note": (
            "Classification only; no DDL, DML, backfill, constraint validation, "
            "or cleanup was executed."
        ),
    }


async def audit_reconciliation(
    database_url: str,
    output_path: str | Path | None = None,
    timeout_ms: int = 15_000,
    batch_size: int = 5_000,
) -> dict[str, Any]:
    engine: AsyncEngine = create_async_engine(database_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            report = await connection.run_sync(
                _run_read_only_reconciliation,
                timeout_ms,
                batch_size,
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
        default="artifacts/codal_instrument_reconciliation_20261207.json",
    )
    parser.add_argument("--timeout-ms", type=int, default=15_000)
    parser.add_argument("--batch-size", type=int, default=5_000)
    args = parser.parse_args()
    report = asyncio.run(
        audit_reconciliation(
            settings.database_url_async,
            args.output,
            timeout_ms=args.timeout_ms,
            batch_size=args.batch_size,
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
