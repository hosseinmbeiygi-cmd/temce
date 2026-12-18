from __future__ import annotations

import ast
from pathlib import Path


def test_backtest_job_definitions_do_not_eagerly_load_service() -> None:
    path = Path(__file__).resolve().parents[3] / "jobs" / "definitions" / "backtest_jobs.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    eager_imports = {
        node.module for node in tree.body if isinstance(node, ast.ImportFrom)
    } | {
        alias.name
        for node in tree.body
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert "services.backtest_service" not in eager_imports, (
        "worker registration must not load the backtest stack before running a job"
    )
