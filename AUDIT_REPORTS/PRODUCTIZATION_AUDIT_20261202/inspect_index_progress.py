"""Read-only index build progress snapshot."""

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
            result = await session.execute(
                text(
                    """
                    SELECT pid, datname, relid::regclass AS table_name, index_relid::regclass AS index_name,
                           phase, lockers_total, lockers_done, blocks_total, blocks_done, tuples_total, tuples_done
                    FROM pg_stat_progress_create_index
                    """
                )
            )
            for row in result.mappings():
                print(dict(row))
    finally:
        await close_database()


if __name__ == "__main__":
    asyncio.run(main())
