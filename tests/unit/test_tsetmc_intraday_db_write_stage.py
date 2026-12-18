from __future__ import annotations

import ast
import hashlib
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "backfill_tsetmc_intraday_gaps.py"


class FakeDbError(Exception):
    def __init__(self, code="53400", message="tuple decompression limit exceeded by operation"):
        super().__init__("private data and connection settings")
        self.pgcode = code
        self.diag = SimpleNamespace(message_primary=message, message_detail="private table and path")


class FakeConnection:
    def __init__(self, failing_stage, error):
        self.failing_stage = failing_stage
        self.error = error
        self.transaction_exit = None

    def __enter__(self):
        return self

    def __exit__(self, exception_type, exception, traceback):
        if exception is None:
            self.fail("commit")
        self.transaction_exit = exception

    def cursor(self):
        return FakeCursor(self)

    def fail(self, stage):
        if stage == self.failing_stage:
            raise self.error


class FakeCursor:
    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def execute(self, sql, params=None):
        stage = next(
            stage for prefix, stage in [
                ("SET LOCAL", "configure"), ("LOCK TABLE", "lock"), ("SELECT count", "reconcile")
            ] if sql.startswith(prefix)
        )
        self.connection.fail(stage)

    def fetchone(self):
        return 1, 5


def load_write_path():
    names = {"insert", "pg_write_failure_fields"}
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8-sig"))
    events = []
    env = {
        "TABLE": "public.test_table",
        "jdatetime": SimpleNamespace(date=SimpleNamespace(fromgregorian=lambda date: date)),
        "date": date,
        "hashlib": hashlib,
        "psycopg2": SimpleNamespace(Error=FakeDbError),
        "already": lambda cur, *_: cur.connection.fail("existing"),
        "execute_values": lambda cur, *_args, **_kwargs: cur.connection.fail("insert"),
        "note": lambda event, **fields: events.append((event, fields)),
    }
    selected = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(SCRIPT), "exec"), env)
    return env["insert"], events


@pytest.mark.parametrize("stage", ("configure", "lock", "existing", "insert", "reconcile", "commit"))
def test_database_failure_records_exact_stage_without_raw_diagnostics(stage):
    insert, events = load_write_path()
    error = FakeDbError()
    conn = FakeConnection(stage, error)
    with pytest.raises(FakeDbError) as raised:
        insert(conn, date(2026, 7, 28), "100", ["symbol"], "symbol", [(1, "090000", 5, Decimal("2"))])
    assert raised.value is error
    if stage != "commit":
        assert conn.transaction_exit is error
    assert events == [
        ("db_write_failed", {"pg_stage": stage, "pg_sqlstate": "53400", "pg_kind": "decompression_limit"})
    ]


@pytest.mark.parametrize(("code", "message", "fields"), [
    ("53400", "tuple decompression limit exceeded by operation: private", {"pg_sqlstate": "53400"}),
    ("57014", "tuple decompression limit exceeded by operation", {"pg_sqlstate": "57014"}),
    ("53400/path", "private", {}),
    ("５３４００", "private", {}),
])
def test_classification_is_strictly_allowlisted(code, message, fields):
    insert, events = load_write_path()
    conn = FakeConnection("insert", FakeDbError(code, message))
    with pytest.raises(FakeDbError):
        insert(conn, date(2026, 7, 28), "100", ["symbol"], "symbol", [(1, "090000", 5, Decimal("2"))])
    assert events == [("db_write_failed", {"pg_stage": "insert", **fields})]


def test_successful_insert_does_not_emit_failure_telemetry():
    insert, events = load_write_path()
    conn = FakeConnection(None, FakeDbError())
    assert insert(conn, date(2026, 7, 28), "100", ["symbol"], "symbol", [(1, "090000", 5, Decimal("2"))]) == 1
    assert events == []

