"""Read-only user inventory without credential fields."""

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
            rows = await session.execute(
                text(
                    """
                    SELECT id, username, email, roles, is_active, is_verified
                    FROM users
                    ORDER BY created_at
                    LIMIT 20
                    """
                )
            )
            for row in rows.mappings():
                print(dict(row))
    finally:
        await close_database()


if __name__ == "__main__":
    asyncio.run(main())
