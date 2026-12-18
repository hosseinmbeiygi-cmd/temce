"""Persistence boundary for legacy-to-master identity evidence."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any

from core.database import AsyncSession, pg_insert, select
from models.instrument import InstrumentModel
from models.instrument_identity import InstrumentIdentityLinkModel
from models.instrument_master import InstrumentMasterModel
from services.instrument_identity_links import prepare_instrument_identity_links


def identity_link_upsert_statement(rows: list[dict[str, Any]]) -> Any:
    """Build an idempotent upsert keyed by the legacy source record."""

    if not rows:
        raise ValueError("at least one identity link is required")
    statement = pg_insert(InstrumentIdentityLinkModel).values(rows)
    return statement.on_conflict_do_update(
        index_elements=["legacy_table", "legacy_key"],
        set_={
            "instrument_id": statement.excluded.instrument_id,
            "match_method": statement.excluded.match_method,
            "evidence": statement.excluded.evidence,
            "status": statement.excluded.status,
            "updated_at": statement.excluded.updated_at,
        },
    )


def chunk_identity_links(
    rows: Iterable[dict[str, Any]], *, batch_size: int = 500
) -> Iterator[list[dict[str, Any]]]:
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


async def sync_instrument_identity_links_from_legacy(
    session: AsyncSession,
    *,
    dry_run: bool = False,
    batch_size: int = 500,
) -> dict[str, Any]:
    """Create exact-ISIN evidence links without changing legacy rows."""

    legacy_table = InstrumentModel.__table__
    master_table = InstrumentMasterModel.__table__
    legacy_result = await session.execute(
        select(legacy_table.c.id, legacy_table.c.symbol, legacy_table.c.isin)
    )
    master_result = await session.execute(
        select(master_table.c.id, master_table.c.l18, master_table.c.isin).where(
            master_table.c.isin.is_not(None)
        )
    )
    prepared, quarantined = prepare_instrument_identity_links(
        legacy_table="instruments",
        legacy_rows=legacy_result.mappings().all(),
        master_rows=master_result.mappings().all(),
    )
    if not dry_run and prepared:
        for batch in chunk_identity_links(prepared, batch_size=batch_size):
            await session.execute(identity_link_upsert_statement(batch))
        await session.commit()
    return {
        "prepared_rows": len(prepared),
        "quarantined_rows": len(quarantined),
        "quarantine_sample": quarantined[:20],
        "dry_run": dry_run,
        "mutated_database": bool(prepared and not dry_run),
    }


__all__ = [
    "chunk_identity_links",
    "identity_link_upsert_statement",
    "sync_instrument_identity_links_from_legacy",
]

