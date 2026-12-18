"""Report archive and database-reference gaps after an archive import run."""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from import_all_intraday_archives import SYMBOLS, discover_archives, load_daily_references, ROOT, db_connect


def latest_events() -> dict[str, dict[str, dict]]:
    latest: dict[str, dict[str, dict]] = defaultdict(dict)
    report_root = ROOT / "artifacts" / "temce-full"
    reports = []
    for meta in SYMBOLS.values():
        candidates = list(report_root.glob(f"archive_import_{meta['slug']}_*.jsonl"))
        if candidates:
            reports.append(max(candidates, key=lambda p: p.stat().st_mtime))
    for report in reports:
        for line in report.read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            ins = event.get("ins_id")
            day = event.get("day")
            if ins in SYMBOLS and day:
                latest[ins][day] = event
    return latest


def build_report() -> dict:
    found = discover_archives()
    events = latest_events()
    with db_connect() as conn:
        references = load_daily_references(conn)
    output = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "policy": "archive-only import; no download, delete, update, or guessed backfill",
        "symbols": {},
    }
    for ins, meta in SYMBOLS.items():
        expected = set(references[ins])
        archived = set(found[ins])
        successful = {
            day for day, event in events[ins].items()
            if event.get("event") in {"imported", "already_complete"}
        }
        failed = {
            day for day, event in events[ins].items()
            if event.get("event") in {"failed", "derived_reference_failed"}
        }
        output["symbols"][meta["slug"]] = {
            "ins_id": ins,
            "symbol": meta["symbol"],
            "reference_days": len(expected),
            "archive_days": len(archived),
            "successful_archive_days": len(successful),
            "failed_archive_days": len(failed),
            "missing_archive_for_reference_days": sorted(expected - archived),
            "failed_days": sorted(failed),
            "unresolved_reference_days": sorted(expected - successful),
            "archive_days_without_independent_reference": sorted(archived - expected),
        }
    return output


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts" / "temce-full" / "intraday_gap_audit_20261210.json")
    args = parser.parse_args()
    report = build_report()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "output": str(args.output),
        "symbols": {
            slug: {
                "reference_days": value["reference_days"],
                "archive_days": value["archive_days"],
                "successful_archive_days": value["successful_archive_days"],
                "failed_archive_days": value["failed_archive_days"],
                "unresolved_reference_days": len(value["unresolved_reference_days"]),
            }
            for slug, value in report["symbols"].items()
        },
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
