"""Wait for Tehran midnight quota reset, refresh bulk tables, then resume intraday backfill.

Run from D:\\temce with the project venv:
    ./venv/Scripts/python.exe -u scripts/quota_midnight_runner.py

The script launches five disjoint intraday workers. The shared budget governor
is the final guard; each worker receives only a slice of the quota remaining
after the bulk refresh, so this runner cannot allocate more than the configured
free-tier ceiling.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TEHRAN = timezone(timedelta(hours=3, minutes=30))
WORKER_COUNT = 5
SYMBOLS_PER_WORKER = 54


def worker_cap_for_remaining(remaining: int, *, worker_count: int = WORKER_COUNT) -> int:
    """Return a per-worker cap whose aggregate cannot exceed ``remaining``."""

    if remaining <= 0 or worker_count <= 0:
        return 0
    return remaining // worker_count


async def wait_for_midnight() -> datetime:
    now = datetime.now(TEHRAN)
    target = now.replace(hour=0, minute=0, second=3, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    wait = (target - now).total_seconds()
    print(f"now={now:%Y-%m-%d %H:%M:%S} target={target:%Y-%m-%d %H:%M:%S} wait={wait:.0f}s", flush=True)
    await asyncio.sleep(wait)
    return target


async def refresh_bulk_tables(bulk_timeout: float = 300) -> None:
    """Refresh the non-per-symbol tables (symbols, index, IME, gold, codal, ...)."""
    cmd = [str(ROOT / "venv" / "Scripts" / "python.exe"), "-u",
           "scripts/backfill_250_working_days.py", "--stage", "realtime"]
    print("refreshing bulk tables: " + " ".join(cmd), flush=True)
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, cwd=str(ROOT),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=bulk_timeout)
        text = out.decode("utf-8", "replace")
        print(text[-4000:], flush=True)
        print(f"bulk refresh exit={proc.returncode}", flush=True)
    except Exception as exc:  # noqa: BLE001 - bulk refresh is best-effort
        print(f"bulk refresh skipped: {type(exc).__name__}: {exc}", flush=True)


async def run_intraday_workers(day_tag: str) -> None:
    from brsapi.budget import get_budget_governor

    stats = await get_budget_governor().stats()
    remaining = stats["global"]["daily_remaining"]
    print(f"quota after bulk refresh: used={stats['global']['daily_count']} remaining={remaining}", flush=True)
    if remaining < 50:
        print("quota already exhausted - skipping intraday workers", flush=True)
        return
    worker_cap = worker_cap_for_remaining(remaining)
    if worker_cap < 1:
        print("no whole worker quota remains - skipping intraday workers", flush=True)
        return

    procs: list[asyncio.subprocess.Process] = []
    with ExitStack() as log_stack:
        for i in range(WORKER_COUNT):
            worker_id = f"d{day_tag}w{i}"
            cmd = [
                str(ROOT / "venv" / "Scripts" / "python.exe"), "-u",
                "scripts/backfill_intraday_funds.py",
                "--max-requests", str(worker_cap),
                "--months", "28",
                "--pause", "0.5",
                "--symbol-offset", str(i * SYMBOLS_PER_WORKER),
                "--symbol-limit", str(SYMBOLS_PER_WORKER),
                "--worker-id", worker_id,
            ]
            log_path = ROOT / "logs" / f"intraday_{worker_id}.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log = log_stack.enter_context(log_path.open("wb"))
            proc = await asyncio.create_subprocess_exec(
                *cmd, cwd=str(ROOT), stdout=log, stderr=asyncio.subprocess.STDOUT,
            )
            procs.append(proc)
            print(f"launched {worker_id} pid={proc.pid} log={log_path.name}", flush=True)

        results = await asyncio.gather(*(p.wait() for p in procs))
    print(f"worker exit codes: {list(results)}", flush=True)

    total = {"requests": 0, "rows_inserted": 0, "failed": 0, "no_data_dates": 0}
    for i in range(WORKER_COUNT):
        worker_id = f"d{day_tag}w{i}"
        path = ROOT / "json" / "brsapi" / f"intraday_quota_progress_{worker_id}.json"
        if not path.exists():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        for key in total:
            total[key] += data.get(key, 0)
        print(f"{worker_id}: req={data.get('requests')} rows={data.get('rows_inserted')} "
              f"stop={data.get('stop_reason')}", flush=True)
    print("TOTAL " + json.dumps(total, ensure_ascii=False), flush=True)

    final = await get_budget_governor().stats()
    print(f"final quota: used={final['global']['daily_count']} "
          f"remaining={final['global']['daily_remaining']} blocked={final['block']['blocked']}", flush=True)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--now", action="store_true",
                        help="skip the midnight wait (quota already reset)")
    parser.add_argument("--bulk-timeout", type=float, default=300)
    parser.add_argument("--skip-bulk", action="store_true",
                        help="do not attempt the bulk realtime refresh first")
    args = parser.parse_args()

    if args.now:
        target = datetime.now(TEHRAN).replace(microsecond=0)
        print(f"running now: {target:%Y-%m-%d %H:%M:%S}", flush=True)
    else:
        target = await wait_for_midnight()
    if args.skip_bulk:
        print("skipping bulk refresh (--skip-bulk)", flush=True)
    else:
        await refresh_bulk_tables(args.bulk_timeout)
    await run_intraday_workers(target.strftime("%Y%m%d"))


if __name__ == "__main__":
    asyncio.run(main())
