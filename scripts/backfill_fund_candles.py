"""Backfill adjusted daily fund candles from BrsApi into PostgreSQL.

This is an operator-run ingestion script. It only inserts/upserts candle rows,
raw payload audit rows, sync logs, and JSON archives; it never fabricates bars
and never deletes existing data.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import text

import core.database as database
from brsapi.client import BrsApiClient
from brsapi.config import BrsApiEndpoints
from brsapi.json_sink import save_json
from brsapi.models import CandlestickModel
from brsapi.parsers.tsetmc import TsetmcParser
from brsapi.repositories.base import BulkUpsertRepository, RawPayloadRepository, SyncLogRepository


def _safe_extra(symbol: str) -> str:
    value = re.sub(r"[^\w\-.\u0600-\u06ff ]+", "_", symbol).strip().replace(" ", "_")
    return value[:80] or "unknown"


async def _symbols(session) -> list[str]:
    # Use the fund universe that has a registered NAV identity, then dedupe by
    # current trading symbol. This avoids downloading aliases twice.
    stmt = text(
        """
        SELECT DISTINCT f.symbol
        FROM funds f
        JOIN (SELECT DISTINCT fund_id FROM fund_nav_history) n
          ON n.fund_id = f.id
        WHERE f.symbol IS NOT NULL AND btrim(f.symbol) <> ''
        ORDER BY f.symbol
        """
    )
    result = await session.execute(stmt)
    return [str(row[0]) for row in result if row[0]]


async def main() -> int:
    await database.init_database()
    assert database.async_session_factory is not None
    client = BrsApiClient()
    await client.start()
    manifest: dict[str, Any] = {
        "source": "https://api.brsapi.ir/Tsetmc/Candlestick.php",
        "endpoint_type": "3",
        "started_at_utc": datetime.now(UTC).isoformat(),
        "symbols_total": 0,
        "symbols_ok": 0,
        "symbols_empty": 0,
        "symbols_failed": 0,
        "rows_seen": 0,
        "errors": [],
    }
    try:
        async with database.async_session_factory() as session:
            symbols = await _symbols(session)
        manifest["symbols_total"] = len(symbols)
        print(f"fund_symbols={len(symbols)}", flush=True)

        for idx, symbol in enumerate(symbols, 1):
            params = {"l18": symbol, "type": "3", "count": "4200"}
            try:
                result = await client.fetch(BrsApiEndpoints.CANDLESTICK, params=params)
                if not result.success:
                    manifest["symbols_failed"] += 1
                    manifest["errors"].append({"symbol": symbol, "error": result.error})
                    print(f"{idx}/{len(symbols)} FAIL {symbol}: {result.error}", flush=True)
                    continue

                response = result.value
                payload = response.data
                json_path = save_json(
                    "tsetmc-fund-candlestick",
                    payload,
                    extra=f"{idx:04d}_{_safe_extra(symbol)}_type3",
                )
                records = TsetmcParser.parse_candlesticks(payload)
                for record in records:
                    record["symbol"] = symbol
                    record["candle_type"] = "3"

                if not records:
                    manifest["symbols_empty"] += 1
                    print(f"{idx}/{len(symbols)} EMPTY {symbol}", flush=True)
                    continue

                payload_text = json.dumps(payload, ensure_ascii=False, default=str)
                async with database.async_session_factory() as session:
                    repo = BulkUpsertRepository(session, CandlestickModel)
                    inserted = await repo.bulk_insert(records)
                    raw_repo = RawPayloadRepository(session)
                    await raw_repo.store(
                        endpoint=BrsApiEndpoints.CANDLESTICK.path,
                        payload=payload_text,
                        status_code=response.status_code,
                        params=params,
                        receive_time=response.received_at,
                        response_latency_ms=response.elapsed_ms,
                    )
                    log_repo = SyncLogRepository(session)
                    await log_repo.record(
                        endpoint=BrsApiEndpoints.CANDLESTICK.path,
                        category="tsetmc",
                        status="success",
                        items_count=len(records),
                        duration_ms=response.elapsed_ms,
                        params=params,
                        outcome="backfill_success",
                    )
                    await session.commit()

                manifest["symbols_ok"] += 1
                manifest["rows_seen"] += len(records)
                print(
                    f"{idx}/{len(symbols)} OK {symbol} bars={len(records)} "
                    f"insert_attempt={inserted} json={json_path}",
                    flush=True,
                )
            except Exception as exc:  # noqa: BLE001 - continue other funds
                manifest["symbols_failed"] += 1
                manifest["errors"].append({"symbol": symbol, "error": f"{type(exc).__name__}: {exc}"})
                print(f"{idx}/{len(symbols)} EXC {symbol}: {type(exc).__name__}: {exc}", flush=True)

        manifest["finished_at_utc"] = datetime.now(UTC).isoformat()
        save_json("tsetmc-fund-candlestick-manifest", manifest, extra="type3")
        print(json.dumps(manifest, ensure_ascii=False), flush=True)
        return 0 if manifest["symbols_failed"] == 0 else 2
    finally:
        await client.stop()
        await database.close_database()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
