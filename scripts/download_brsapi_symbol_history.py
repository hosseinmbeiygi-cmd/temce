"""One-shot, quota-aware BrsApi TSETMC history downloader.

The command downloads one symbol's complete provider history to an artifact
file. It does not write to PostgreSQL; importing is intentionally a separate,
idempotent operation after the payload has been audited.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from brsapi.budget import get_budget_governor
from brsapi.client import BrsApiClient, BrsApiEndpoints
from brsapi.config import settings as brsapi_settings
from scripts.download_brsapi_ayar_history import (
    _history_records,
    _safe_error,
    _tehran_date,
    _write_json,
    summarize_history_payload,
)


def _safe_filename(value: str) -> str:
    """Keep artifact names stable without exposing arbitrary path segments."""
    cleaned = re.sub(r"[^\w\-]+", "_", value, flags=re.UNICODE).strip("_")
    return cleaned or "symbol"


async def download_symbol(
    symbol: str,
    target_days: int,
    output_root: Path,
) -> tuple[int, dict[str, Any]]:
    folder = output_root / f"brsapi_background_{_safe_filename(symbol)}_{_tehran_date()}"
    folder.mkdir(parents=True, exist_ok=True)
    governor = get_budget_governor()
    before = await governor.stats()
    global_before = before.get("global", {})
    report: dict[str, Any] = {
        "symbol": symbol,
        "target_days": target_days,
        "endpoint": BrsApiEndpoints.HISTORY_PRICE.path,
        "params": {"type": "0", "l18": symbol},
        "database_write": False,
        "request_policy": {"max_retries": 0, "requests_expected": 1},
        "budget_before": before,
    }
    _write_json(folder / "status_running.json", {"status": "running", **report})

    reason: str | None = None
    if before.get("block", {}).get("blocked"):
        reason = "provider_blocked"
    elif int(global_before.get("daily_remaining", 0)) < 1:
        reason = "daily_budget_exhausted"
    elif int(global_before.get("5min_count", 0)) >= int(global_before.get("5min_limit", 1000)):
        reason = "five_minute_budget_exhausted"
    if reason:
        report.update({"status": "skipped", "reason": reason, "budget_after": before})
        _write_json(folder / "attempt_report.json", report)
        return 3, report

    old_enabled = brsapi_settings.enabled
    old_retries = brsapi_settings.max_retries
    brsapi_settings.enabled = True
    brsapi_settings.max_retries = 0
    client = BrsApiClient()
    try:
        await client.start()
        report["request_attempted"] = True
        result = await client.fetch(
            BrsApiEndpoints.HISTORY_PRICE,
            params={"type": "0", "l18": symbol},
        )
        if result.success and result.value is not None:
            payload = result.value.data
            records = _history_records(payload)
            summary = summarize_history_payload(payload)
            stem = _safe_filename(symbol)
            _write_json(folder / f"history_price_{stem}.json", payload)
            report.update(
                {
                    "status": "downloaded",
                    "http_status": result.value.status_code,
                    "elapsed_ms": result.value.elapsed_ms,
                    "payload_summary": summary,
                    "target_met": len(records) >= target_days,
                    "target_shortfall": max(0, target_days - len(records)),
                }
            )
        else:
            report.update(
                {
                    "status": "failed",
                    "error_code": result.error_code,
                    "error": _safe_error(result.error),
                }
            )
    finally:
        await client.stop()
        brsapi_settings.enabled = old_enabled
        brsapi_settings.max_retries = old_retries

    after = await governor.stats()
    report["budget_after"] = after
    report["budget_delta"] = {
        "daily_count": int(after.get("global", {}).get("daily_count", 0))
        - int(global_before.get("daily_count", 0)),
        "5min_count": int(after.get("global", {}).get("5min_count", 0))
        - int(global_before.get("5min_count", 0)),
    }
    _write_json(folder / "attempt_report.json", report)
    return (0 if report["status"] == "downloaded" else 2), report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--target-days", type=int, default=1000)
    parser.add_argument("--output-root", type=Path, default=Path("artifacts"))
    args = parser.parse_args()
    code, report = asyncio.run(download_symbol(args.symbol, args.target_days, args.output_root))
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
