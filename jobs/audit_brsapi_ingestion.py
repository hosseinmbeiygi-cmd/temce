"""Audit and clean offline BrsApi JSON exports before database ingestion.

This module is deliberately storage-only: it never imports the database layer and
never performs an insert.  A separate ingestion job can consume the cleaned tree
after the report has been reviewed.  Unknown payloads are rejected rather than
silently copied into a path that may later be treated as trusted market data.
"""

from __future__ import annotations

# When invoked as ``python jobs/audit_brsapi_ingestion.py``, Python places the
# ``jobs`` directory first on ``sys.path``.  This repository has a local
# ``jobs/types.py`` module, so move the repository root ahead of it before
# importing the standard library's ``types`` dependency chain.
if __package__ in {None, ""}:
    import os
    import sys

    _BOOTSTRAP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sys.path[0] = _BOOTSTRAP_ROOT

import argparse
import json
import math
import re
from pathlib import Path
from typing import Any

_TIME_RE = re.compile(r"^\d{2}:\d{2}:\d{2}")
_MAX_ERROR_SAMPLES = 100


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _non_negative(value: Any) -> bool:
    number = _number(value)
    return number is not None and number >= 0


def _positive(value: Any) -> bool:
    number = _number(value)
    return number is not None and number > 0


def _dataset_kind(path: Path, payload: Any) -> str:
    name = path.name.lower()
    relative = str(path).lower().replace("\\", "/")
    if "manifest" in name:
        return "manifest"
    if "nav" in relative or (
        isinstance(payload, dict) and {"psubtran", "predtran"} & set(payload)
    ):
        return "nav"
    if "candlestick" in relative or (
        isinstance(payload, dict)
        and any(key in payload for key in ("candle_daily_adjusted", "candlestick", "candles"))
    ):
        return "candlestick"
    if "intraday" in relative:
        return "intraday"
    if "allsymbol" in name:
        return "all_symbols"
    if isinstance(payload, list) and payload:
        first = payload[0]
        if isinstance(first, dict) and {"time", "price", "volume"} <= set(first):
            return "intraday"
        if isinstance(first, dict) and ({"l18", "isin"} & set(first)):
            return "all_symbols"
    return "unknown"


def _validate_nav(record: Any) -> str | None:
    if not isinstance(record, dict):
        return "record_not_object"
    if not str(record.get("l18") or record.get("symbol") or "").strip():
        return "missing_symbol"
    # A NAV row must carry both financial legs.  A name-only response is not a
    # price snapshot and must never become a trusted database record.
    if not _positive(record.get("psubtran")):
        return "invalid_or_zero_psubtran"
    if not _positive(record.get("predtran")):
        return "invalid_or_zero_predtran"
    return None


def _validate_order_book(record: dict[str, Any]) -> str | None:
    for level in range(1, 6):
        keys = (
            f"zd{level}", f"qd{level}", f"pd{level}",
            f"zo{level}", f"qo{level}", f"po{level}",
        )
        for key in keys:
            if key in record and not _non_negative(record[key]):
                return f"negative_or_invalid_orderbook_{key}"
    return None


def _validate_symbol(record: Any) -> str | None:
    if not isinstance(record, dict):
        return "record_not_object"
    if not str(record.get("l18") or "").strip():
        return "missing_l18"
    if not str(record.get("isin") or "").strip():
        return "missing_isin"
    return _validate_order_book(record)


def _validate_candle(record: Any) -> str | None:
    if not isinstance(record, dict):
        return "record_not_object"
    if not str(record.get("date") or "").strip():
        return "missing_date"
    for key in ("open", "high", "low", "close"):
        if not _positive(record.get(key)):
            return f"invalid_{key}"
    if not _non_negative(record.get("volume", 0)):
        return "invalid_volume"
    open_price = float(record["open"])
    high = float(record["high"])
    low = float(record["low"])
    close = float(record["close"])
    if high < max(open_price, close) or low > min(open_price, close) or low > high:
        return "ohlc_inconsistent"
    return None


def _validate_trade(record: Any) -> str | None:
    if not isinstance(record, dict):
        return "record_not_object"
    if not _TIME_RE.match(str(record.get("time") or "")):
        return "invalid_time"
    if not _positive(record.get("price")):
        return "invalid_price"
    if not _non_negative(record.get("volume")):
        return "invalid_volume"
    if "value" in record and not _non_negative(record["value"]):
        return "invalid_value"
    return None


def _counter() -> dict[str, int]:
    return {
        "files": 0,
        "accepted_files": 0,
        "rejected_files": 0,
        "empty_files": 0,
        "total_records": 0,
        "accepted_records": 0,
        "rejected_records": 0,
    }


def audit_brsapi_tree(
    source_dir: str | Path,
    cleaned_dir: str | Path | None = None,
    *,
    write_cleaned: bool = False,
    report_path: str | Path | None = None,
) -> dict[str, Any]:
    """Audit JSON exports and optionally write a mirrored cleaned tree.

    The result is JSON-serializable and contains counts per dataset, rejected
    file/record samples, and the exact source/output roots.  No DB connection is
    opened by this function.
    """
    source = Path(source_dir).resolve()
    if not source.is_dir():
        raise FileNotFoundError(f"BrsApi source directory does not exist: {source}")
    output = Path(cleaned_dir).resolve() if cleaned_dir is not None else None
    report: dict[str, Any] = {
        "source_dir": str(source),
        "cleaned_dir": str(output) if output else None,
        "write_cleaned": bool(write_cleaned),
        "files_seen": 0,
        "files_valid": 0,
        "files_rejected": 0,
        "empty_files": 0,
        "records_total": 0,
        "records_accepted": 0,
        "records_rejected": 0,
        "by_dataset": {kind: _counter() for kind in ("manifest", "nav", "all_symbols", "candlestick", "intraday")},
        "error_samples": [],
        "rejected_files": [],
    }

    def error(path: Path, reason: str, record_index: int | None = None) -> None:
        if len(report["error_samples"]) >= _MAX_ERROR_SAMPLES:
            return
        item: dict[str, Any] = {"file": str(path.relative_to(source)), "reason": reason}
        if record_index is not None:
            item["record_index"] = record_index
        report["error_samples"].append(item)

    for path in sorted(source.rglob("*.json")):
        report["files_seen"] += 1
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            report["files_rejected"] += 1
            report["rejected_files"].append(str(path.relative_to(source)))
            error(path, f"invalid_json:{type(exc).__name__}")
            continue

        # Classify against the source-relative path.  The temporary parent
        # directory used by tests (or an operator's workspace name) must not
        # accidentally contain tokens such as ``nav`` or ``intraday``.
        kind = _dataset_kind(path.relative_to(source), payload)
        counts = report["by_dataset"].setdefault(kind, _counter())
        counts["files"] += 1
        cleaned_payload: Any = None
        accepted = 0
        rejected = 0
        empty_payload = False

        if kind == "manifest":
            cleaned_payload = payload
            accepted = 0
        elif kind == "nav":
            records = payload if isinstance(payload, list) else [payload]
            empty_payload = isinstance(payload, list) and not payload
            kept: list[Any] = []
            for index, record in enumerate(records):
                reason = _validate_nav(record)
                if reason:
                    rejected += 1
                    error(path, reason, index)
                else:
                    kept.append(record)
            accepted = len(kept)
            cleaned_payload = kept if isinstance(payload, list) else (kept[0] if kept else None)
        elif kind == "candlestick":
            if not isinstance(payload, dict):
                rejected = 1
                error(path, "candlestick_payload_not_object")
            else:
                key = next((k for k in ("candle_daily_adjusted", "candlestick", "candles") if isinstance(payload.get(k), list)), None)
                if key is None:
                    rejected = 1
                    error(path, "missing_candle_list")
                else:
                    empty_payload = not payload[key]
                    kept = []
                    for index, record in enumerate(payload[key]):
                        reason = _validate_candle(record)
                        if reason:
                            rejected += 1
                            error(path, reason, index)
                        else:
                            kept.append(record)
                    accepted = len(kept)
                    cleaned_payload = dict(payload)
                    cleaned_payload[key] = kept
        elif kind in {"intraday", "all_symbols"}:
            if not isinstance(payload, list):
                rejected = 1
                error(path, "payload_not_list")
            else:
                empty_payload = not payload
                validator = _validate_trade if kind == "intraday" else _validate_symbol
                kept = []
                for index, record in enumerate(payload):
                    reason = validator(record)
                    if reason:
                        rejected += 1
                        error(path, reason, index)
                    else:
                        kept.append(record)
                accepted = len(kept)
                cleaned_payload = kept
        else:
            rejected = 1
            error(path, "unknown_dataset")

        total = accepted + rejected
        report["records_total"] += total
        report["records_accepted"] += accepted
        report["records_rejected"] += rejected
        counts["total_records"] += total
        counts["accepted_records"] += accepted
        counts["rejected_records"] += rejected
        if empty_payload:
            report["empty_files"] += 1
            counts["empty_files"] += 1

        if accepted or kind == "manifest" or empty_payload:
            report["files_valid"] += 1
            counts["accepted_files"] += 1
            if write_cleaned:
                if output is None:
                    raise ValueError("cleaned_dir is required when write_cleaned=True")
                destination = output / path.relative_to(source)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_text(json.dumps(cleaned_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        else:
            report["files_rejected"] += 1
            counts["rejected_files"] += 1
            report["rejected_files"].append(str(path.relative_to(source)))

    if report_path is not None:
        destination = Path(report_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit and clean BrsApi JSON exports")
    parser.add_argument("--source", default="data/brsapi")
    parser.add_argument("--cleaned", default="data/brsapi_cleaned")
    parser.add_argument("--report", default="audit_brsapi_report.json")
    parser.add_argument("--write-cleaned", action="store_true")
    args = parser.parse_args()
    report = audit_brsapi_tree(
        args.source,
        args.cleaned,
        write_cleaned=args.write_cleaned,
        report_path=args.report,
    )
    print(json.dumps({k: report[k] for k in ("files_seen", "files_valid", "files_rejected", "empty_files", "records_total", "records_accepted", "records_rejected")}, ensure_ascii=False))
    return 0 if report["files_rejected"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())

