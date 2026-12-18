"""Quarantine and remove only the five verified unusable quote rows."""

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sqlalchemy import text

from core.database import close_database, init_database, session_scope

QUOTE_IDS = (
    "quote_ec51d091c10649e1bd69776c",
    "quote_e989e89ba9f04e8c9d62a956",
    "quote_e4b48f6976554a2aaa79aedb",
    "quote_9ad83feac3e743c5a8708937",
    "quote_eb1705116f8c4cac97ac9a59",
)


async def main() -> None:
    await init_database()
    try:
        async with session_scope() as session:
            for quote_id in QUOTE_IDS:
                row = (
                    await session.execute(
                        text(
                            """
                            SELECT id, instrument_id, data_source
                            FROM quotes
                            WHERE id = :quote_id
                              AND (symbol IS NULL OR btrim(symbol) = '')
                              AND (date IS NULL OR btrim(date) = '')
                            """
                        ),
                        {"quote_id": quote_id},
                    )
                ).mappings().one_or_none()
                if row is None:
                    raise RuntimeError(f"guard_failed:{quote_id}")

                details = json.dumps(
                    {
                        "quote_id": quote_id,
                        "instrument_id": row["instrument_id"],
                        "action": "quarantined_then_removed",
                        "reason": "missing_symbol_and_date",
                    },
                    ensure_ascii=True,
                )
                await session.execute(
                    text(
                        """
                        INSERT INTO market_data_quality_events
                            (source, instrument, observed_at, severity, reason, details)
                        VALUES (:source, :instrument, NULL, 'error',
                                'invalid_quote_identity', CAST(:details AS jsonb))
                        """
                    ),
                    {
                        "source": row["data_source"] or "unknown",
                        "instrument": row["instrument_id"] or "unknown",
                        "details": details,
                    },
                )
                await session.execute(
                    text("DELETE FROM quotes WHERE id = :quote_id"),
                    {"quote_id": quote_id},
                )
                print(f"quarantined_and_removed={quote_id}", flush=True)
    finally:
        await close_database()


if __name__ == "__main__":
    asyncio.run(main())
