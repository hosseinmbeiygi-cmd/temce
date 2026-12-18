"""Tabdeal must remain an administrator-only integration until it is tenant-scoped.

The current Tabdeal client uses one server-side credential and its persisted
orders, trades, balances, and account snapshots have no owner column.  A
regular authenticated SaaS user must therefore not be able to reach this
surface.  This test records the fail-closed routing decision.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROUTER_FILE = Path(__file__).resolve().parents[3] / "apps" / "api" / "router.py"


def test_tabdeal_mount_uses_admin_dependency() -> None:
    tree = ast.parse(ROUTER_FILE.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "include_router"
        ):
            continue
        prefix = next(
            (kw.value.value for kw in node.keywords if kw.arg == "prefix" and isinstance(kw.value, ast.Constant)),
            None,
        )
        if prefix != "/tabdeal":
            continue
        dependencies = next((kw.value for kw in node.keywords if kw.arg == "dependencies"), None)
        assert isinstance(dependencies, ast.Name)
        assert dependencies.id == "_require_admin"
        return
    raise AssertionError("The /tabdeal router mount was not found")
