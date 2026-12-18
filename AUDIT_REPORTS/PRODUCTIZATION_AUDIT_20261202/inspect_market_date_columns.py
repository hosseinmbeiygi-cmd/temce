"""Read-only schema and sample report for quote/trade date provenance."""

import asyncio
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sqlalchemy import text

from core.database import close_database, init_database, session_scope


async def main() -> None:
    await init_database()
    try:
        async with session_scope(readonly=True) as session:
            columns = await session.execute(
                text(
                    """
                    SELECT table_name, column_name, data_type, is_nullable
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name IN ('quotes', 'trades')
                      AND column_name IN ('date', 'gregorian_date', 'shamsi_date')
                    ORDER BY table_name, column_name
                    """
                )
            )
            print("columns=", [dict(row) for row in columns.mappings()])
    finally:
        await close_database()


if __name__ == "__main__":
    asyncio.run(main())
