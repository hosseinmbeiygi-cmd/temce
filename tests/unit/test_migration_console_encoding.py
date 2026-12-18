"""Regression coverage for Windows migration output encoding."""

import ast
from pathlib import Path


def _printed_string_literals(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    values: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or node.func.id != "print":
            continue
        for argument in node.args:
            if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                values.append(argument.value)
    return values


def test_migration_print_literals_are_cp1252_safe_on_windows() -> None:
    migration_dir = Path(__file__).parents[2] / "migrations" / "versions"
    failures: list[str] = []

    for path in sorted(migration_dir.glob("*.py")):
        for value in _printed_string_literals(path):
            try:
                value.encode("cp1252")
            except UnicodeEncodeError:
                failures.append(f"{path.name}: {value!r}")

    assert failures == [], "migration output must not crash on the default Windows console: " + "; ".join(failures)
