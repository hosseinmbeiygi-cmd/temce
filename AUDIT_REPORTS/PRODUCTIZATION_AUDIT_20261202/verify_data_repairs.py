"""Read-only proof for the production data repair and constraints."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sqlalchemy import text

from core.database import close_database, init_database, session_scope


async def main() -> None:
    await init_database()
    try:
        async with session_scope(readonly=True) as session:
            constraints = await session.execute(
                text(
                    """
                    SELECT conname, convalidated
                    FROM pg_constraint
                    WHERE conname IN (
                        'ck_quotes_identity', 'ck_quotes_nonnegative',
                        'ck_quotes_ohlc_order', 'ck_trades_identity',
                        'ck_trades_nonnegative'
                    )
                    ORDER BY conname
                    """
                )
            )
            events = await session.execute(
                text(
                    """
                    SELECT reason, COUNT(*) AS rows
                    FROM market_data_quality_events
                    WHERE reason = 'invalid_quote_identity'
                    GROUP BY reason
                    """
                )
            )
            remaining = await session.execute(
                text(
                    """
                    SELECT COUNT(*) AS rows
                    FROM quotes
                    WHERE id IN (
                        'quote_ec51d091c10649e1bd69776c',
                        'quote_e989e89ba9f04e8c9d62a956',
                        'quote_e4b48f6976554a2aaa79aedb',
                        'quote_9ad83feac3e743c5a8708937',
                        'quote_eb1705116f8c4cac97ac9a59'
                    )
                    """
                )
            )
            print("constraints=", [dict(row) for row in constraints.mappings()])
            print("quality_events=", [dict(row) for row in events.mappings()])
            print("removed_quote_ids_remaining=", remaining.scalar_one())
    finally:
        await close_database()


if __name__ == "__main__":
    asyncio.run(main())
