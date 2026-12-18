#!/usr/bin/env python3
"""Download a bounded BrsApi AllSymbols snapshot without touching the DB.

This command is intentionally narrower than the historical full-update script:
it performs at most one request for each of the five documented market groups,
uses the shared BrsApi client/budget governor, and writes only raw JSON files.
It never creates tables, runs migrations, or writes application records.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# Allow direct execution from ``scripts\`` as well as module execution.
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from brsapi.client import close_client, get_client
from brsapi.config import ALL_SYMBOLS_MARKET_TYPES, BrsApiEndpoints
from brsapi.config import settings as brsapi_settings

MAX_REQUESTS = len(ALL_SYMBOLS_MARKET_TYPES)
_PLACEHOLDER_KEYS = frozenset({"", "your-brsapi-api-key", "yourapikey", "your_api_key"})
_STOP_ON_ERROR_CODES = frozenset(
    {"provider_blocked", "quota_exhausted", "budget_soft_limit", "circuit_open"}
)
_SENSITIVE_QUERY_RE = re.compile(
    r"([?&](?:key|api_key|token|secret|password)=)[^&\s]+",
    re.IGNORECASE,
)


def normalize_types(raw: str | None) -> tuple[str, ...]:
    """Return sorted, unique AllSymbols types and reject unsafe input."""

    values = tuple(dict.fromkeys(item.strip() for item in (raw or "1,2,3,4,5").split(",") if item.strip()))
    allowed = set(ALL_SYMBOLS_MARKET_TYPES)
    if not values or any(value not in allowed for value in values):
        raise ValueError("types must contain only 1, 2, 3, 4, 5")
    if len(values) > MAX_REQUESTS:
        raise ValueError("a snapshot may issue at most five AllSymbols requests")
    return tuple(sorted(values, key=int))


def _validate_live_configuration() -> None:
    if not brsapi_settings.enabled:
        raise RuntimeError("BRSAPI_ENABLED=true is required for a live download")
    if brsapi_settings.api_key.strip().lower() in _PLACEHOLDER_KEYS:
        raise RuntimeError("BRSAPI_API_KEY is missing or still a placeholder")
    if not brsapi_settings.verify_ssl:
        raise RuntimeError("BRSAPI_VERIFY_SSL=true is required for a live download")


def _output_path(output_dir: Path, symbol_type: str, fetched_at: datetime) -> Path:
    stamp = fetched_at.strftime("%Y%m%dT%H%M%SZ")
    return output_dir / f"AllSymbols_type_{symbol_type}_{stamp}.json"


def _redact_text(value: str) -> str:
    return _SENSITIVE_QUERY_RE.sub(r"\1[REDACTED]", value)


def _redact_report_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _redact_report_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_report_value(item) for item in value]
    if isinstance(value, str):
        return _redact_text(value)
    return value


def write_attempt_report(path: Path, report: dict[str, Any]) -> None:
    """Write an attempt report atomically, with query credentials redacted."""

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_name(f"{path.name}.tmp")
    temporary_path.write_text(
        json.dumps(_redact_report_value(report), ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    temporary_path.replace(path)


def cli_exit_code(report: dict[str, Any]) -> int:
    """Return a failure code for any snapshot that did not complete."""

    return 0 if report.get("status") == "completed" else 3


async def download_snapshot(
    *,
    types: tuple[str, ...],
    output_dir: Path,
) -> dict[str, Any]:
    """Fetch and save the selected groups; no database access is performed."""

    _validate_live_configuration()
    if len(types) > MAX_REQUESTS:
        raise ValueError("a snapshot may issue at most five AllSymbols requests")

    output_dir.mkdir(parents=True, exist_ok=True)
    client = await get_client()
    reports: list[dict[str, Any]] = []
    output_files_written = 0
    stop_code: str | None = None
    try:
        for symbol_type in types:
            result = await client.fetch(
                BrsApiEndpoints.ALL_SYMBOLS,
                params={"type": symbol_type},
            )
            if not result.success:
                reports.append(
                    {
                        "type": symbol_type,
                        "success": False,
                        "error": _redact_text(result.error or "unknown error"),
                        "error_code": result.error_code,
                    }
                )
                if result.error_code in _STOP_ON_ERROR_CODES:
                    stop_code = result.error_code
                    break
                continue

            fetched_at = datetime.now(UTC).replace(microsecond=0)
            path = _output_path(output_dir, symbol_type, fetched_at)
            temporary_path = path.with_name(f"{path.name}.tmp")
            temporary_path.write_text(
                json.dumps(result.value.data, ensure_ascii=False, indent=2, default=str),
                encoding="utf-8",
            )
            temporary_path.replace(path)
            count = len(result.value.data) if isinstance(result.value.data, list) else 1
            output_files_written += 1
            reports.append(
                {"type": symbol_type, "success": True, "records": count, "path": str(path)}
            )
    finally:
        await close_client()

    completed = sum(1 for item in reports if item["success"])
    return {
        "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "operation": "bounded_all_symbols_snapshot",
        "requested_types": list(types),
        "max_requests": MAX_REQUESTS,
        "requested": len(types),
        "attempted": len(reports),
        "completed": completed,
        "output_files_written": output_files_written,
        "database_mutated": False,
        "migration_executed": False,
        "api_key_logged": False,
        "status": stop_code or ("completed" if completed == len(types) else "partial_failure"),
        "reports": reports,
    }


def main() -> None:
    if sys.stdout.encoding and sys.stdout.encoding.upper() != "UTF-8":
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if sys.stderr.encoding and sys.stderr.encoding.upper() != "UTF-8":
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Bounded BrsApi AllSymbols JSON downloader")
    parser.add_argument("--types", default="1,2,3,4,5", help="Comma-separated groups (subset of 1..5)")
    parser.add_argument("--output-dir", type=Path, default=Path("data") / "brsapi_live")
    parser.add_argument("--report", type=Path, help="Write a redacted attempt report to this path")
    args = parser.parse_args()
    started_at = datetime.now(UTC).replace(microsecond=0)
    report_path = args.report or Path("artifacts") / (
        f"brsapi_download_attempt_{started_at.strftime('%Y%m%dT%H%M%SZ')}.json"
    )
    try:
        result = asyncio.run(
            download_snapshot(types=normalize_types(args.types), output_dir=args.output_dir)
        )
    except Exception as exc:  # noqa: BLE001 - CLI must leave an auditable failure record
        result = {
            "generated_at": started_at.isoformat(),
            "operation": "bounded_all_symbols_snapshot",
            "requested_types": args.types,
            "max_requests": MAX_REQUESTS,
            "requested": 0,
            "attempted": 0,
            "completed": 0,
            "output_files_written": 0,
            "database_mutated": False,
            "migration_executed": False,
            "api_key_logged": False,
            "status": "configuration_error",
            "error": _redact_text(str(exc)),
            "reports": [],
        }
        write_attempt_report(report_path, result)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        raise SystemExit(2) from exc
    write_attempt_report(report_path, result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(cli_exit_code(result))


if __name__ == "__main__":
    main()
