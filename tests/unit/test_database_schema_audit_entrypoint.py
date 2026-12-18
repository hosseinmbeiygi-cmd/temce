from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_database_schema_audit_help_runs_as_documented() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "database_schema_audit.py"), "--help"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "Read-only database/schema audit" in result.stdout
