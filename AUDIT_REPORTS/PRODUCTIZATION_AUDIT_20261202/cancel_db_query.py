"""Cancel explicitly supplied PostgreSQL backend PIDs; no data mutation."""

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sqlalchemy import text

from core.database import close_database, init_database, session_scope


async def main() -> None:
    pids = [int(value) for value in os.environ["CANCEL_PIDS"].split(",")]
    await init_database()
    try:
        async with session_scope(readonly=True) as session:
            for pid in pids:
                row = (
                    await session.execute(
                        text(
                            "SELECT CAST(:pid AS integer) AS pid, "
                            "pg_cancel_backend(CAST(:pid AS integer)) AS cancelled"
                        ),
                        {"pid": pid},
                    )
                ).mappings().one()
                print(dict(row))
    finally:
        await close_database()


if __name__ == "__main__":
    asyncio.run(main())
