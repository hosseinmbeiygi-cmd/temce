"""One-shot, resumable AllSymbols(type=1..5) backfill against the local DB."""

import asyncio
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from brsapi.client import get_client
from brsapi.services.sync_service import BrsApiSyncService
from core.database import get_session

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_all_symbols_full_results.json")


def configure_utf8_output() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


async def main() -> None:
    configure_utf8_output()
    start = time.time()
    client = await get_client()
    async for session in get_session():
        service = BrsApiSyncService(client=client)
        reports = await service.sync_all_symbols_by_types(
            session, symbol_types=("1", "2", "3", "4", "5")
        )
        result = {
            "types": [
                {
                    "type": type_name,
                    "success": report.success,
                    "outcome": report.outcome,
                    "items": report.items_count,
                    "error": report.error,
                }
                for type_name, report in zip(("1", "2", "3", "4", "5"), reports, strict=True)
            ],
            "success": all(report.success for report in reports),
            "reports": len(reports),
            "duration_seconds": round(time.time() - start, 1),
        }
        with open(OUT, "w", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2)
        print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
