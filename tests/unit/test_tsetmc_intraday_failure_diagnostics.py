from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "backfill_tsetmc_intraday_gaps.py"
_TREE = ast.parse(_SCRIPT.read_text(encoding="utf-8"))
_FUNCTION = next(node for node in _TREE.body if isinstance(node, ast.FunctionDef) and node.name == "pg_cancel_category")
_LOCAL = {}
# Execute only the actual pure classifier, never import or start the downloader.
exec(compile(ast.Module(body=[_FUNCTION], type_ignores=[]), str(_SCRIPT), "exec"), _LOCAL)
pg_cancel_category = _LOCAL["pg_cancel_category"]


@pytest.mark.parametrize(
    "code, message, expected",
    [
        ("57014", "canceling statement due to statement timeout", "statement_timeout"),
        ("57014", "canceling statement due to user request", "external_cancel"),
        ("57014", "a localized or unknown message with a private value", "query_canceled_unspecified"),
        ("57014", None, "query_canceled_unspecified"),
        ("55P03", "canceling statement due to statement timeout", None),
        (None, "canceling statement due to statement timeout", None),
        ("57014", "prefix canceling statement due to statement timeout arbitrary text", "query_canceled_unspecified"),
    ],
)
def test_only_fixed_categories_leave_the_diagnostic_boundary(code, message, expected) -> None:
    exc = RuntimeError("private connection or row data")
    exc.pgcode = code
    exc.diag = SimpleNamespace(message_primary=message)
    assert pg_cancel_category(exc) == expected


def test_driverless_failure_has_no_postgres_category() -> None:
    assert pg_cancel_category(ValueError("private row")) is None


def test_official_worker_wires_category_without_replacing_stop_policy() -> None:
    source = (Path(__file__).resolve().parents[2] / "scripts" / "backfill_tsetmc_intraday_gaps.py").read_text(
        encoding="utf-8"
    )
    assert "pg_cancel_category(e)" in source and "pg_cancel_kind" in source
    assert "if failures >= 12:" in source and "stopped after repeated failures" in source
