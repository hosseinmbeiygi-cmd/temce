"""Run the archive-only import first, then the BrsApi raw backfill.

The ordering prevents a provider request for a day that is already present in
an archive but has not yet been inserted into the database.  The archive
importer is insert-only and idempotent; its non-zero exit code for rejected
archives is recorded but does not prevent the BrsApi phase from starting.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

from scripts.download_brsapi_trade_days_background import SYMBOLS, run


ROOT = Path(__file__).resolve().parents[1]
REPORT_ROOT = ROOT / "artifacts" / "temce-full"


def main() -> int:
    REPORT_ROOT.mkdir(parents=True, exist_ok=True)
    archive_report = REPORT_ROOT / "archive_import_followup_20261211.jsonl"
    log_path = REPORT_ROOT / "archive_then_brsapi_20261211.log"
    command = [
        sys.executable,
        "-m",
        "scripts.import_all_intraday_archives",
        "--apply",
        "--report",
        str(archive_report),
    ]
    with log_path.open("a", encoding="utf-8") as log:
        log.write(json.dumps({"phase": "archive_import", "command": command}, ensure_ascii=False) + "\n")
        completed = subprocess.run(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, check=False)
        log.write(json.dumps({"phase": "archive_import_finished", "returncode": completed.returncode}) + "\n")
        log.flush()

    result = asyncio.run(run(SYMBOLS, 1000, ROOT / "artifacts"))
    with log_path.open("a", encoding="utf-8") as log:
        log.write(json.dumps({"phase": "brsapi_finished", "result": result}, ensure_ascii=False, default=str) + "\n")
    artifact_dir = result.get("artifact_dir")
    if artifact_dir:
        import_report = REPORT_ROOT / "brsapi_transaction_db_import_20261211.json"
        import_command = [
            sys.executable,
            "-m",
            "scripts.import_brsapi_transaction_artifacts",
            "--run-dir",
            str(artifact_dir),
            "--report",
            str(import_report),
        ]
        with log_path.open("a", encoding="utf-8") as log:
            log.write(json.dumps({"phase": "brsapi_db_import", "command": import_command}, ensure_ascii=False) + "\n")
            imported = subprocess.run(import_command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, check=False)
            log.write(json.dumps({"phase": "brsapi_db_import_finished", "returncode": imported.returncode}) + "\n")
    return 0 if result.get("status") in {"completed", "stopped_budget_or_provider"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
