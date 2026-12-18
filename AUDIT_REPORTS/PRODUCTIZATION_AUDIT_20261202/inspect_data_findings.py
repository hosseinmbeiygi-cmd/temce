"""Read-only samples for exact data-quality findings."""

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
            checks = {
                "invalid_quotes": """
                    SELECT id, symbol, date, time, timeframe, price_close, price_last,
                           created_at, data_source
                    FROM quotes
                    WHERE symbol IS NULL OR btrim(symbol) = ''
                       OR date IS NULL OR btrim(date) = ''
                    LIMIT 20
                """,
                "trade_side_samples": """
                    SELECT id, symbol, date, time, side, price, volume,
                           created_at, data_source
                    FROM trades
                    LIMIT 10
                """,
                "quote_zero_price_samples": """
                    SELECT id, symbol, date, timeframe, price_last, price_close,
                           price_open, price_high, price_low, data_source
                    FROM quotes
                    WHERE price_last = 0 OR price_close = 0 OR price_open = 0
                       OR price_high = 0 OR price_low = 0
                    LIMIT 10
                """,
            }
            for name, query in checks.items():
                print(f"[{name}]")
                rows = await session.execute(text(query))
                for row in rows.mappings():
                    print(dict(row))
    finally:
        await close_database()


if __name__ == "__main__":
    asyncio.run(main())
