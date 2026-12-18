"""Persistence boundary for the canonical BrsApi instrument registry."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any

from brsapi.models.tsetmc import SymbolDetailModel
from core.database import AsyncSession, pg_insert, select
from models.instrument_master import InstrumentMasterModel
from services.instrument_master_sync import prepare_instrument_master_rows


def instrument_master_upsert_statement(rows: list[dict[str, Any]]) -> Any:
    """Build an idempotent PostgreSQL upsert keyed by the provider id."""

    if not rows:
        raise ValueError("at least one instrument master row is required")
    statement = pg_insert(InstrumentMasterModel).values(rows)
    update_columns = {
        key: getattr(statement.excluded, key)
        for key in rows[0]
        if key not in {"id", "created_at"}
    }
    return statement.on_conflict_do_update(index_elements=["id"], set_=update_columns)


def chunk_instrument_master_rows(
    rows: Iterable[dict[str, Any]],
    *,
    batch_size: int = 500,
) -> Iterator[list[dict[str, Any]]]:
    """Yield bounded batches so asyncpg stays below its bind-parameter limit."""

    if batch_size <= 0:
        raise ValueError("batch_size must be positive")
    batch: list[dict[str, Any]] = []
    for row in rows:
        batch.append(row)
        if len(batch) >= batch_size:
            yield batch
            batch = []
    if batch:
        yield batch


async def sync_instrument_master_from_symbol_details(
    session: AsyncSession,
    *,
    symbols: list[str] | None = None,
    dry_run: bool = False,
    batch_size: int = 500,
) -> dict[str, Any]:
    """Sync the latest provider-backed details into ``instrument_master``.

    The source is read through the table expression instead of the ORM entity
    because legacy databases may contain multiple historical rows per
    ``ins_id`` while the current ORM declares that field as a primary key.
    """

    statement = select(SymbolDetailModel.__table__).where(
        SymbolDetailModel.__table__.c.ins_id.is_not(None),
        SymbolDetailModel.__table__.c.symbol.is_not(None),
    )
    if symbols is not None:
        normalized_symbols = [str(symbol).strip() for symbol in symbols if str(symbol).strip()]
        if not normalized_symbols:
            return {
                "source_rows": 0,
                "prepared_rows": 0,
                "quarantined_rows": 0,
                "quarantine_sample": [],
                "dry_run": dry_run,
                "mutated_database": False,
            }
        statement = statement.where(SymbolDetailModel.__table__.c.symbol.in_(normalized_symbols))

    result = await session.execute(statement)
    source_rows = result.mappings().all()
    prepared, quarantined = prepare_instrument_master_rows(source_rows)
    if not dry_run and prepared:
        for batch in chunk_instrument_master_rows(prepared, batch_size=batch_size):
            await session.execute(instrument_master_upsert_statement(batch))
        await session.commit()
    return {
        "source_rows": len(source_rows),
        "prepared_rows": len(prepared),
        "quarantined_rows": len(quarantined),
        "quarantine_sample": quarantined[:20],
        "dry_run": dry_run,
        "mutated_database": bool(prepared and not dry_run),
    }

