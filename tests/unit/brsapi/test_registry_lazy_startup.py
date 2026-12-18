"""Regression for import-free descriptor registration and deferred implementation."""

import ast
from pathlib import Path

_SOURCE = Path(__file__).resolve().parents[3] / "brsapi" / "jobs" / "registry.py"


def _registry_ast() -> ast.Module:
    return ast.parse(_SOURCE.read_bytes(), filename=str(_SOURCE))


def test_registry_does_not_eagerly_import_ingestion_services() -> None:
    names = {node.module for node in _registry_ast().body if isinstance(node, ast.ImportFrom)}
    assert "brsapi.services.sync_service" not in names


def test_registration_includes_gold_and_market_without_provider_implementation() -> None:
    """Execute the real assembly functions with recording registries and schedules."""
    funcs = {"get_brsapi_job_registry", "register_all_brsapi_jobs"}
    selected = [
        node for node in _registry_ast().body
        if isinstance(node, ast.FunctionDef) and node.name in funcs
    ]
    assert len(selected) == 2
    assert not any(isinstance(node, (ast.Import, ast.ImportFrom)) for f in selected for node in ast.walk(f))

    class RecordingRegistry:
        def __init__(self):
            self.names = []

        def register_many(self, schedules):
            self.names.extend(schedules)

    ns = {
        "_registry": None,
        "BrsApiJobRegistry": RecordingRegistry,
        "BRsAPI_SYNC_JOBS": ["brsapi_all_symbols"],
        "GOLD_DESK_JOBS": ["gold_snapshot"],
    }
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(_SOURCE), "exec"), ns)
    first = ns["register_all_brsapi_jobs"]()
    assert first.names == ["brsapi_all_symbols", "gold_snapshot"]
    assert ns["register_all_brsapi_jobs"]() is first
    assert len(first.names) == 2
