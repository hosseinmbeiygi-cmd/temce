"""Launch one fixed Codal sample, check it every two minutes, never retry it."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import UTC, date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "artifacts" / "codal_public_archive"
SCRIPT = ROOT / "scripts" / "backfill_codal_five_symbols.py"
INTERVAL_SECONDS = 120
MAX_CHECKS = 5


def events(path):
    result = []
    with path.open("rb") as f:
        for line in f:
            try:
                row = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if isinstance(row, dict):
                result.append(row)
    return result


def snapshot(path):
    rows = events(path)
    pages = [e for e in rows if e.get("event") == "focused_page_verified"]
    last = rows[-1] if rows else {}
    return {
        "pages_logged": len(pages),
        "matched_rows": sum(e["matched"] for e in pages if type(e.get("matched")) is int),
        "withheld_rows": sum(e["held"] for e in pages if type(e.get("held")) is int),
        "last_event": last.get("event"),
        "last_event_utc": last.get("utc"),
    }


def main():
    import msvcrt

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-approved-five", action="store_true", required=True)
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--end", required=True, type=date.fromisoformat)
    args = parser.parse_args()
    if not (0 <= (args.end-args.start).days <= 1096) or args.end > datetime.now(UTC).date():
        parser.error("require ordered dates, at most three years, not future")
    if not OUT.is_dir() or not SCRIPT.is_file():
        parser.error("expected focused worker or archive unavailable")
    with (OUT / "focused_supervision.lock").open("a+b") as owner:
        try:
            owner.seek(0)
            msvcrt.locking(owner.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            print("focused Codal supervision already running, no attempt made")
            return 2
        base = "codal_five_" + datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        path = OUT / (base + ".stdout.jsonl")
        err = OUT / (base + ".stderr.log")
        monitor = OUT / (base + ".monitor.jsonl")
        with monitor.open("x", encoding="utf-8") as report:
            def note(event, **fields):
                row = json.dumps(dict(utc=datetime.now(UTC).isoformat(), event=event, **fields), ensure_ascii=True)
                report.write(row + chr(10))
                report.flush()
                print(row, flush=True)

            with path.open("xb") as stdout, err.open("xb") as stderr:
                proc = subprocess.Popen(
                    [sys.executable, "-X", "utf8", "-u", "-B", str(SCRIPT), "--start", args.start.isoformat(),
                     "--end", args.end.isoformat(), "--max-requests", "5"],
                    cwd=ROOT, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                    creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
                )
            note("monitor_started", run=base, interval_seconds=INTERVAL_SECONDS)
            for count in range(1, MAX_CHECKS+1):
                try:
                    code = proc.wait(timeout=INTERVAL_SECONDS)
                except subprocess.TimeoutExpired:
                    note("checked_running", check=count, **snapshot(path))
                    continue
                note("terminal", returncode=code, stderr_bytes=err.stat().st_size, **snapshot(path))
                return code
            note("monitor_limit", **snapshot(path))
            return 2


if __name__ == "__main__":
    raise SystemExit(main())
