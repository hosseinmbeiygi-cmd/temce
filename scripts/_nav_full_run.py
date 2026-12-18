"""Full NAV sync run (mirrors SyncNavAllJob) — resumable summary.

Usage:  python scripts/_nav_full_run.py 2> scripts/_nav_full_run.log
"""
import asyncio
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from brsapi.client import get_client
from brsapi.services.sync_service import BrsApiSyncService
from core.database import get_session

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_nav_full_results.json")


def configure_utf8_output() -> None:
    """Keep Persian fund symbols printable on Windows console redirection."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


async def main() -> None:
    configure_utf8_output()
    client = await get_client()
    start = time.time()
    async for session in get_session():
        service = BrsApiSyncService(client=client)
        syms = await service._get_fund_symbols(session)
        print(f"[run] total clean fund symbols: {len(syms)}", flush=True)

        # sync_nav_all performs one set-based "already has today's NAV" query
        # before sleeping between only the symbols that still need a request.
        # This avoids an 11-second delay for every already-complete fund.
        timeout_seconds = max(900, len(syms) * 15 + 300)
        report = await asyncio.wait_for(
            service.sync_nav_all(session, symbols=syms, sleep_seconds=0.6),
            timeout=timeout_seconds,
        )
        skipped = list(getattr(report, "skipped_symbols", []) or [])
        failed = list(getattr(report, "failed_symbols", []) or [])
        not_applicable = list(getattr(report, "not_applicable_symbols", []) or [])
        ok_count = max(0, len(syms) - len(skipped) - len(failed) - len(not_applicable))
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "total_candidates": len(syms),
                    "success": report.success,
                    "items": report.items_count,
                    "error": report.error,
                    "ok_count": ok_count,
                    "skipped": skipped,
                    "failed": failed,
                    "not_applicable": not_applicable,
                },
                f,
                ensure_ascii=False,
                indent=1,
            )

        print(f"\n[summary] total={len(syms)} ok={ok_count} items={report.items_count} skipped={len(skipped)} failed={len(failed)} "
              f"duration={time.time() - start:.0f}s", flush=True)
        print(f"[summary] failed_sample={failed[:30]}", flush=True)

if __name__ == "__main__":
    asyncio.run(main())
