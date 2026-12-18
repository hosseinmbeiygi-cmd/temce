from __future__ import annotations

from scripts.import_brsapi_transaction_artifacts import (
    _instrument_ref,
    _load_existing_totals,
    advisory_lock_statement,
    build_import_plan,
    filter_requested_days,
    filter_requested_symbols,
    split_import_batches,
)


def test_build_import_plan_skips_complete_days_and_keeps_partial_days() -> None:
    expected = {
        "موج": {"1405-01-02": (2, 30), "1405-01-01": (1, 10)},
    }
    existing = {
        "موج": {"1405-01-02": (2, 30), "1405-01-01": (1, 9)},
    }

    plan = build_import_plan(expected, existing)

    assert plan == [("موج", "1405-01-01", (1, 10))]


def test_split_import_batches_groups_pending_files_for_bulk_insert() -> None:
    pending = [("موج", f"1405-01-{day:02d}", (1, day)) for day in range(1, 6)]

    batches = list(split_import_batches(pending, batch_size=2))

    assert batches == [pending[:2], pending[2:4], pending[4:]]


def test_load_existing_totals_short_circuits_when_target_table_is_empty() -> None:
    class Cursor:
        def __init__(self) -> None:
            self.queries: list[str] = []

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, query, _params=()):
            self.queries.append(query)

        def fetchone(self):
            return (False,)

    class Connection:
        def __init__(self) -> None:
            self.cursor_instance = Cursor()

        def cursor(self):
            return self.cursor_instance

    connection = Connection()

    totals = _load_existing_totals(connection, ["موج"])

    assert totals == {"موج": {}}
    assert len(connection.cursor_instance.queries) == 1


def test_load_existing_totals_can_be_disabled_for_large_resume_imports() -> None:
    class Connection:
        def cursor(self):
            raise AssertionError("the database scan must be skipped")

    totals = _load_existing_totals(Connection(), ["موج"], enabled=False)

    assert totals == {"موج": {}}


def test_filter_requested_symbols_limits_worker_scope() -> None:
    assert filter_requested_symbols(["اهرم", "موج", "وبملت"], ["موج"]) == ["موج"]
    assert filter_requested_symbols(["اهرم", "موج"], None) == ["اهرم", "موج"]


def test_filter_requested_days_limits_import_to_the_completed_day() -> None:
    from pathlib import Path

    paths = [Path("1405-01-02.json"), Path("1405-01-01.json")]

    assert filter_requested_days(paths, {"1405-01-02"}) == [paths[0]]


def test_instrument_ref_prefers_indexed_instrument_master_lookup() -> None:
    class Cursor:
        def __init__(self) -> None:
            self.queries: list[str] = []

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, query, _params=()):
            self.queries.append(query)

        def fetchone(self):
            return ("instrument-1",)

    class Connection:
        def __init__(self) -> None:
            self.cursor_instance = Cursor()

        def cursor(self):
            return self.cursor_instance

    connection = Connection()

    assert _instrument_ref(connection, "موج") == "instrument-1"
    assert len(connection.cursor_instance.queries) == 1
    assert "public.instruments" in connection.cursor_instance.queries[0]


def test_bulk_import_uses_transaction_advisory_lock_statement() -> None:
    assert "pg_advisory_xact_lock" in advisory_lock_statement()
