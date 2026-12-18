"""Bounded virtual-user load test for the local API.

This intentionally keeps the request concurrency bounded while still creating
the requested number of virtual users. Each virtual user performs one safe,
read-only request, so the test can run against a developer database without
mutating application data.

Example:
    python tests/load/run_virtual_users.py --users 100000 \
        --endpoint /api/v1/health/ready --spawn-rate 2000 --max-inflight 1000
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import statistics
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp


@dataclass(slots=True)
class Result:
    status: int | None
    latency_ms: float
    error: str | None = None


def _percentile(values: list[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, math.ceil((percentile / 100) * len(ordered)) - 1)
    return ordered[index]


async def _request(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    url: str,
    timeout: float,
) -> Result:
    async with semaphore:
        started = time.perf_counter()
        try:
            async with session.get(url, timeout=timeout) as response:
                await response.read()
                return Result(response.status, (time.perf_counter() - started) * 1000)
        except Exception as exc:  # noqa: BLE001 - report all client-side failures
            return Result(None, (time.perf_counter() - started) * 1000, type(exc).__name__)


async def run(args: argparse.Namespace) -> dict[str, Any]:
    connector = aiohttp.TCPConnector(
        limit=args.max_inflight,
        limit_per_host=args.max_inflight,
        ttl_dns_cache=300,
        enable_cleanup_closed=True,
    )
    timeout = aiohttp.ClientTimeout(total=args.timeout)
    semaphore = asyncio.Semaphore(args.max_inflight)
    results: list[Result] = []
    started = time.perf_counter()

    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
        pending: list[asyncio.Task[Result]] = []
        for offset in range(0, args.users, args.spawn_rate):
            batch_size = min(args.spawn_rate, args.users - offset)
            pending.extend(
                asyncio.create_task(
                    _request(session, semaphore, f"{args.base_url.rstrip('/')}{args.endpoint}", args.timeout)
                )
                for _ in range(batch_size)
            )
            if offset + batch_size < args.users:
                await asyncio.sleep(1)
        results = await asyncio.gather(*pending)

    elapsed = time.perf_counter() - started
    latencies = [result.latency_ms for result in results]
    statuses = Counter(str(result.status) if result.status is not None else "client_error" for result in results)
    errors = Counter(result.error for result in results if result.error)
    successful = sum(200 <= (result.status or 0) < 400 for result in results)
    return {
        "base_url": args.base_url,
        "endpoint": args.endpoint,
        "virtual_users": args.users,
        "requests": len(results),
        "max_inflight": args.max_inflight,
        "spawn_rate": args.spawn_rate,
        "elapsed_seconds": round(elapsed, 3),
        "throughput_requests_per_second": round(len(results) / elapsed, 2) if elapsed else 0.0,
        "successful_requests": successful,
        "error_rate_percent": round((len(results) - successful) * 100 / len(results), 3) if results else 0.0,
        "status_counts": dict(statuses),
        "client_errors": dict(errors),
        "latency_ms": {
            "min": round(min(latencies), 2) if latencies else 0.0,
            "mean": round(statistics.fmean(latencies), 2) if latencies else 0.0,
            "p50": round(_percentile(latencies, 50), 2),
            "p95": round(_percentile(latencies, 95), 2),
            "p99": round(_percentile(latencies, 99), 2),
            "max": round(max(latencies), 2) if latencies else 0.0,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--endpoint", default="/api/v1/health/ready")
    parser.add_argument("--users", type=int, default=100_000)
    parser.add_argument("--spawn-rate", type=int, default=2_000)
    parser.add_argument("--max-inflight", type=int, default=1_000)
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if min(args.users, args.spawn_rate, args.max_inflight) < 1:
        parser.error("users, spawn-rate, and max-inflight must be positive")

    result = asyncio.run(run(args))
    payload = json.dumps(result, ensure_ascii=False, indent=2)
    print(payload)
    if args.output:
        args.output.write_text(payload + "\n", encoding="utf-8")
    return 0 if result["error_rate_percent"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
