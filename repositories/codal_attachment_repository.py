"""Persistence helpers for canonical scoping of Codal attachments."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from brsapi.models.codal import CodalAnnouncementModel, CodalAttachmentModel
from models.instrument_master import InstrumentMasterModel


def codal_attachment_reconciliation_statement() -> Any:
    """Build the safe parent/provider-backed attachment identity update.

    The announcement's provider ``ins_id`` is the only identity source.  A
    symbol string is deliberately not consulted because Codal also contains
    non-security notices and long institution names that are not unique
    market identifiers.
    """

    attachment = CodalAttachmentModel.__table__
    announcement = CodalAnnouncementModel.__table__
    master = InstrumentMasterModel.__table__
    return (
        update(attachment)
        .where(
            attachment.c.announcement_id == announcement.c.id,
            announcement.c.ins_id.is_not(None),
            master.c.id == announcement.c.ins_id,
            master.c.completeness_status.in_(('complete', 'partial')),
            attachment.c.instrument_id.is_distinct_from(announcement.c.ins_id),
        )
        .values(instrument_id=announcement.c.ins_id)
    )


async def reconcile_codal_attachment_instrument_ids(
    session: AsyncSession,
    *,
    dry_run: bool = False,
    batch_size: int = 5_000,
) -> dict[str, Any]:
    """Link attachments only through an existing trusted provider identity."""

    if batch_size <= 0:
        raise ValueError('batch_size must be positive')

    if dry_run:
        attachment = CodalAttachmentModel.__table__
        announcement = CodalAnnouncementModel.__table__
        master = InstrumentMasterModel.__table__
        count_statement = (
            select(func.count())
            .select_from(attachment)
            .join(announcement, attachment.c.announcement_id == announcement.c.id)
            .join(master, master.c.id == announcement.c.ins_id)
            .where(
                announcement.c.ins_id.is_not(None),
                master.c.completeness_status.in_(('complete', 'partial')),
                attachment.c.instrument_id.is_distinct_from(announcement.c.ins_id),
            )
        )
        result = await session.execute(count_statement)
        return {
            'candidate_rows': int(result.scalar_one() or 0),
            'updated_rows': 0,
            'dry_run': True,
            'mutated_database': False,
        }

    # A single UPDATE over the historical attachment table can hold locks for
    # too long on a private PostgreSQL instance.  Commit bounded CTE batches;
    # each batch repeats the same provider-backed predicates and is therefore
    # safe to resume after an interruption.
    batch_statement = text(
        """
        WITH candidates AS (
            SELECT a.id, n.ins_id
            FROM brsapi_codal_attachments AS a
            JOIN brsapi_codal_announcements AS n
              ON n.id = a.announcement_id
            JOIN instrument_master AS m
              ON m.id = n.ins_id
            WHERE n.ins_id IS NOT NULL
              AND m.completeness_status IN ('complete', 'partial')
              AND a.instrument_id IS DISTINCT FROM n.ins_id
            ORDER BY a.id
            LIMIT :batch_size
            FOR UPDATE OF a SKIP LOCKED
        )
        UPDATE brsapi_codal_attachments AS a
        SET instrument_id = candidates.ins_id,
            updated_at = now()
        FROM candidates
        WHERE a.id = candidates.id
        """
    )
    updated_rows = 0
    while True:
        result = await session.execute(batch_statement, {'batch_size': batch_size})
        changed = int(result.rowcount or 0)
        await session.commit()
        updated_rows += changed
        if changed == 0:
            break
    return {
        'candidate_rows': updated_rows,
        'updated_rows': updated_rows,
        'dry_run': False,
        'mutated_database': bool(updated_rows),
    }


__all__ = [
    'codal_attachment_reconciliation_statement',
    'reconcile_codal_attachment_instrument_ids',
]

