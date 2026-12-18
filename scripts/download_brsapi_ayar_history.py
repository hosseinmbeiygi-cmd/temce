"""Download Ayar's BrsApi history once, without touching the database.

This is intentionally a small, auditable one-off downloader.  It uses the
shared BrsApi budget governor and disables retries so a provider failure cannot
silently spend additional requests.  Database insertion is a separate step.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

# Make both ``python -m scripts...`` and the documented direct script form
# resolve the repository packages consistently.
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from brsapi.budget import get_budget_governor
from brsapi.client import BrsApiClient, BrsApiEndpoints
from brsapi.config import settings as brsapi_settings


TEHRAN = ZoneInfo("Asia/Tehran")
SYMBOL = "عیار"


def _history_records(payload: Any) -> list[dict[str, Any]]:
    """Extract history records from the list/dict envelopes used by BrsApi."""
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in ("data", "result", "items", "history"):
            nested = payload.get(key)
            if isinstance(nested, list):
                return [item for item in nested if isinstance(item, dict)]
            if isinstance(nested, dict):
                records = _history_records(nested)
                if records:
                    return records
    return []


def summarize_history_payload(payload: Any) -> dict[str, Any]:
    """Return a non-sensitive, deterministic summary of a history response."""
    records = _history_records(payload)
    dates = sorted(
        {
            str(record["date"])
            for record in records
            if record.get("date") not in (None, "")
        }
    )
    return {
        "record_count": len(records),
        "unique_date_count": len(dates),
        "min_date": dates[0] if dates else None,
        "max_date": dates[-1] if dates else None,
    }


def _safe_error(value: str | None) -> str | None:
    if value is None:
        return None
    redacted = value
    if brsapi_settings.api_key:
        redacted = redacted.replace(brsapi_settings.api_key, "[REDACTED]")
    return re.sub(r"([?&]key=)[^&\s]+", r"\1[REDACTED]", redacted)


def _tehran_date() -> str:
    return datetime.now(TEHRAN).strftime("%Y%m%d")


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )


async def download(output_root: Path) -> tuple[int, dict[str, Any]]:
    artifact_dir = output_root / f"brsapi_live_ayar_{_tehran_date()}"
    artifact_dir.mkdir(parents=True, exist_ok=True)
    governor = get_budget_governor()
    before = await governor.stats()
    before_global = before.get("global", {})
    report: dict[str, Any] = {
        "symbol": SYMBOL,
        "endpoint": BrsApiEndpoints.HISTORY_PRICE.path,
        "params": {"type": "0", "l18": SYMBOL},
        "database_write": False,
        "request_policy": {"max_retries": 0, "requests_expected": 1},
        "budget_before": before,
    }

    if before.get("block", {}).get("blocked"):
        report.update({"status": "skipped", "reason": "provider_blocked"})
        report["budget_after"] = before
        _write_json(artifact_dir / "attempt_report.json", report)
        return 3, report
    if int(before_global.get("daily_remaining", 0)) < 1:
        report.update({"status": "skipped", "reason": "daily_budget_exhausted"})
        report["budget_after"] = before
        _write_json(artifact_dir / "attempt_report.json", report)
        return 3, report
    if int(before_global.get("5min_count", 0)) >= int(before_global.get("5min_limit", 1000)):
        report.update({"status": "skipped", "reason": "five_minute_budget_exhausted"})
        report["budget_after"] = before
        _write_json(artifact_dir / "attempt_report.json", report)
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
            params={"type": "0", "l18": SYMBOL},
        )
        if result.success and result.value is not None:
            payload = result.value.data
            _write_json(artifact_dir / "history_price_ayar.json", payload)
            report.update(
                {
                    "status": "downloaded",
                    "http_status": result.value.status_code,
                    "elapsed_ms": result.value.elapsed_ms,
                    "payload_summary": summarize_history_payload(payload),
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
        - int(before_global.get("daily_count", 0)),
        "5min_count": int(after.get("global", {}).get("5min_count", 0))
        - int(before_global.get("5min_count", 0)),
    }
    _write_json(artifact_dir / "attempt_report.json", report)
    return (0 if report["status"] == "downloaded" else 2), report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-root",
        type=Path,
        default=Path("artifacts"),
        help="Directory in which the dated artifact folder is created",
    )
    args = parser.parse_args()
    code, report = asyncio.run(download(args.output_root))
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
