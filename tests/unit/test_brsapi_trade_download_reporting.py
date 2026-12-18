from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path

from scripts.audit_brsapi_transaction_coverage import build_symbol_coverage
from scripts.download_brsapi_trade_days_background import (
    DayImportPipeline,
    _db_snapshot,
    _db_transaction_days,
    allocate_run_dir,
    configure_preflight_connection,
    import_completed_day,
    resolve_run_dir,
)


def test_allocate_run_dir_never_overwrites_an_existing_same_day_run(tmp_path: Path) -> None:
    first = allocate_run_dir(tmp_path, now=datetime(2026, 12, 12, 8, 30, 0))
    first.mkdir()

    second = allocate_run_dir(tmp_path, now=datetime(2026, 12, 12, 8, 30, 0))

    assert second != first
    assert second.name.startswith("brsapi_trade_backfill_20261212_")


def test_resolve_run_dir_reuses_an_explicit_interrupted_run(tmp_path: Path) -> None:
    existing = tmp_path / "brsapi_trade_backfill_20261213_012341"
    existing.mkdir()

    assert resolve_run_dir(tmp_path, existing) == existing


def test_build_symbol_coverage_separates_complete_missing_and_partial_days() -> None:
    expected = {"1405-01-02": (2, 30), "1405-01-01": (1, 10), "1404-12-29": (3, 60)}
    existing = {"1405-01-02": (2, 30), "1405-01-01": (1, 9)}

    report = build_symbol_coverage("موج", expected, existing)

    assert report["expected_days"] == 3
    assert report["complete_days"] == 1
    assert report["partial_days"] == 1
    assert report["missing_days"] == 1
    assert report["complete_day_list"] == ["1405-01-02"]
    assert report["partial_day_list"] == ["1405-01-01"]
    assert report["missing_day_list"] == ["1404-12-29"]


def test_preflight_connection_is_read_only_and_has_a_statement_timeout() -> None:
    class Cursor:
        def __init__(self) -> None:
            self.sql: list[str] = []

        def __enter__(self) -> Cursor:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def execute(self, sql: str) -> None:
            self.sql.append(sql)

    class Connection:
        def __init__(self) -> None:
            self.cursor_obj = Cursor()
            self.session: dict[str, object] = {}

        def set_session(self, **kwargs: object) -> None:
            self.session = kwargs

        def cursor(self) -> Cursor:
            return self.cursor_obj

    conn = Connection()

    configure_preflight_connection(conn)

    assert conn.session == {"readonly": True, "autocommit": False}
    assert conn.cursor_obj.sql == ["SET LOCAL statement_timeout='90000ms'"]


def test_db_preflight_reads_only_transaction_totals_needed_for_deduplication(monkeypatch) -> None:
    class Cursor:
        def __init__(self) -> None:
            self.sql: list[str] = []

        def __enter__(self) -> Cursor:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def execute(self, sql: str, *_: object) -> None:
            self.sql.append(sql)
            if "brsapi_historical_daily" in sql:
                raise AssertionError("historical snapshot must not block transaction download")

        def fetchall(self) -> list[tuple[object, ...]]:
            return []

    class Connection:
        def __init__(self) -> None:
            self.cursor_obj = Cursor()

        def set_session(self, **_: object) -> None:
            return None

        def cursor(self) -> Cursor:
            return self.cursor_obj

        def close(self) -> None:
            return None

    conn = Connection()
    monkeypatch.setattr(
        "scripts.download_brsapi_trade_days_background.psycopg2_connect",
        lambda **_: conn,
    )

    snapshot = _db_snapshot(("موج",))

    assert snapshot["symbols"]["موج"]["transaction_days"] == []
    assert all("brsapi_historical_daily" not in sql for sql in conn.cursor_obj.sql)


def test_db_preflight_defers_database_lookup_until_history_dates_are_known(monkeypatch) -> None:
    class Cursor:
        def __init__(self) -> None:
            self.calls: list[tuple[str, tuple[object, ...]]] = []
            self.current_symbol = ""

        def __enter__(self) -> Cursor:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def execute(self, sql: str, params: tuple[object, ...] | None = None) -> None:
            params = params or ()
            self.calls.append((sql, params))
            if params:
                self.current_symbol = str(params[0])

        def fetchall(self) -> list[tuple[object, ...]]:
            if self.current_symbol == "موج":
                return [("1405-01-02",)]
            return []

    class Connection:
        def __init__(self) -> None:
            self.cursor_obj = Cursor()

        def set_session(self, **_: object) -> None:
            return None

        def cursor(self) -> Cursor:
            return self.cursor_obj

        def close(self) -> None:
            return None

    conn = Connection()
    monkeypatch.setattr(
        "scripts.download_brsapi_trade_days_background.psycopg2_connect",
        lambda **_: conn,
    )

    snapshot = _db_snapshot(("موج", "اهرم"))

    symbol_calls = [(sql, params) for sql, params in conn.cursor_obj.calls if params]
    assert symbol_calls == []
    assert snapshot["symbols"]["موج"]["transaction_days"] == []


def test_db_transaction_days_uses_expected_date_filter(monkeypatch) -> None:
    class Cursor:
        def __enter__(self) -> Cursor:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def execute(self, sql: str, params: tuple[object, ...] | None = None) -> None:
            self.sql = sql
            self.params = params or ()

        def fetchall(self) -> list[tuple[str]]:
            return [("1405-01-02",)]

    class Connection:
        def __init__(self) -> None:
            self.cursor_obj = Cursor()

        def set_session(self, **_: object) -> None:
            return None

        def cursor(self) -> Cursor:
            return self.cursor_obj

        def close(self) -> None:
            return None

    conn = Connection()
    monkeypatch.setattr(
        "scripts.download_brsapi_trade_days_background.psycopg2_connect",
        lambda **_: conn,
    )

    result = _db_transaction_days("موج", ["1405-01-02", "1405-01-01"])

    assert result == {"1405-01-02"}
    assert "trade_date = ANY" in conn.cursor_obj.sql


def test_import_completed_day_uses_single_day_idempotent_import(monkeypatch, tmp_path: Path) -> None:
    calls: list[dict[str, object]] = []

    def fake_import_run(run_dir, report_path, **kwargs):
        calls.append({"run_dir": run_dir, "report_path": report_path, **kwargs})
        return {"summary": {"imported": 2, "failed": 0}}

    import scripts.import_brsapi_transaction_artifacts as importer

    monkeypatch.setattr(importer, "import_run", fake_import_run)

    result = import_completed_day(tmp_path, "موج", "1405-01-02")

    assert result["summary"]["failed"] == 0
    assert calls == [{
        "run_dir": tmp_path,
        "report_path": tmp_path / "db_import" / "موج" / "1405-01-02.json",
        "scan_existing": False,
        "requested_symbols": ["موج"],
        "requested_days": {"موج": {"1405-01-02"}},
    }]


def test_day_import_pipeline_keeps_imports_ordered_while_download_can_continue(monkeypatch, tmp_path: Path) -> None:
    order: list[str] = []

    def fake_import(run_dir, symbol, day):
        order.append(day)
        return {"summary": {"imported": 3, "failed": 0}}

    import scripts.download_brsapi_trade_days_background as downloader

    monkeypatch.setattr(downloader, "import_completed_day", fake_import)
    report: dict[str, object] = {}
    pipeline = DayImportPipeline(tmp_path, "موج", report)

    async def exercise() -> None:
        await pipeline.schedule("1405-01-02")
        await pipeline.schedule("1405-01-01")
        await pipeline.flush()

    asyncio.run(exercise())

    assert order == ["1405-01-02", "1405-01-01"]
    assert report["database_imported_rows"] == 6
