"""Read-only snapshot of active PostgreSQL sessions."""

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
            rows = await session.execute(
                text(
                    """
                    SELECT pid, application_name, client_addr, query_start,
                           state, wait_event_type, wait_event,
                           now() - xact_start AS age,
                           left(query, 180) AS query
                    FROM pg_stat_activity
                    WHERE datname = current_database()
                      AND pid <> pg_backend_pid()
                      AND (state <> 'idle' OR xact_start IS NOT NULL)
                    ORDER BY pid
                    """
                )
            )
            for row in rows.mappings():
                print(dict(row))
    finally:
        await close_database()


if __name__ == "__main__":
    asyncio.run(main())
