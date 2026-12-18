"""Fake-only scratch driver regressions. No network or process is opened."""
import runpy
import socket
import subprocess
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import Connection
from sqlalchemy.engine import URL

DRIVER = SimpleNamespace(**runpy.run_path(str(
    Path(__file__).resolve().parents[2] / "scripts" / "temce_migration_scratch_driver_20261208.py"
)))
GATE = DRIVER.GATE


@pytest.fixture(autouse=True)
def no_network_or_process(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("network or subprocess invoked")
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)


@pytest.fixture
def rig(monkeypatch):
    approval = GATE.new_approval(suite="stamp", owner_approval=True)
    directory = GATE.SCRATCH_BASE / approval.instance / "pgdata"
    target = GATE.Target(GATE.HOST, GATE.PORT, directory, "temce_scratch_" + approval.instance,
                         "scratch_" + approval.instance, approval.nonce)
    postmaster = DRIVER.BIN / "postgres.exe"
    proof = DRIVER.ProcessProof(8124, 12345, postmaster, directory, target.host, target.port,
                                "7824460904813601019", approval.nonce, object())
    monkeypatch.setitem(DRIVER.verify_process.__globals__, "_exe", lambda name: DRIVER.BIN / name)
    monkeypatch.setitem(GATE.validate_target.__globals__, "_safe_existing_dir", Mock())
    return approval, target, proof


@pytest.mark.parametrize("changes", [
    {"pid": 8125}, {"created_ns": 12346}, {"executable": Path(r"C:\Temp\postgres.exe")},
    {"port": 5432}, {"retained_handle": object()}, {"system_identifier": "1"},
    {"data_dir": Path(r"G:\restore")}, {"nonce": ""},
])
def test_stop_proof_rejects_changed_process(rig, changes):
    approval, target, proof = rig
    DRIVER.verify_process(target, approval, proof, proof)
    with pytest.raises(DRIVER.ScratchError, match="identity mismatch"):
        DRIVER.verify_process(target, approval, proof, replace(proof, **changes))


def test_allowlisted_command_plan_never_contains_credential(rig, monkeypatch):
    approval, target, _ = rig
    monkeypatch.setattr(Path, "iterdir", lambda self: iter(()))
    argv = DRIVER.native_plan(target, approval, phase="init")
    assert argv[0] == DRIVER.BIN / "initdb.exe"
    assert "--pwprompt" in argv
    assert approval.password not in " ".join(map(str, argv))
    assert approval.nonce not in " ".join(map(str, argv))
    with pytest.raises(DRIVER.ScratchError, match="unsupported"):
        DRIVER.native_plan(target, approval, phase="stop")
    monkeypatch.setattr(Path, "iterdir", lambda self: iter((self / "PG_VERSION",)))
    with pytest.raises(DRIVER.ScratchError, match="empty"):
        DRIVER.native_plan(target, approval, phase="init")


@pytest.fixture
def simulated(rig, monkeypatch):
    import psycopg2
    from alembic import command
    from sqlalchemy.dialects.postgresql.psycopg2 import PGDialect_psycopg2
    from sqlalchemy.pool import NullPool

    approval, target, proof = rig
    connection = Mock(spec=Connection)
    connection.closed = False
    connection.invalidated = False
    connection.in_transaction.return_value = True
    real_dialect = PGDialect_psycopg2(dbapi=psycopg2)
    connection.dialect = real_dialect

    class FakeRaw:
        closed = 0
        autocommit = False

        def get_dsn_parameters(self):
            return {"host": target.host, "hostaddr": target.host, "port": str(target.port),
                    "dbname": target.database, "user": target.role}

    # No DBAPI connection constructor ever runs. The built-in dialect and
    # no-reuse pool above are real; the checked-out connection itself is a double.
    monkeypatch.setattr(psycopg2.extensions, "connection", FakeRaw)
    connection.connection = SimpleNamespace(driver_connection=FakeRaw())
    connection.engine = SimpleNamespace(
        url=URL.create("postgresql+psycopg2", username=target.role, password=approval.password,
                       database=target.database, host=target.host, port=target.port),
        dialect=real_dialect, pool=NullPool(lambda: pytest.fail("unexpected physical checkout")),
    )
    state = SimpleNamespace(revision=None)
    row = {"host": target.host, "port": target.port, "data_dir": str(target.data_dir), "database": target.database,
               "session_role": target.role, "effective_role": target.role, "version_num": 180004,
               "system_identifier": proof.system_identifier, "nonce": approval.nonce}

    def execute(stmt):
        if str(stmt) == DRIVER.SQL_IDENTITY:
            return SimpleNamespace(mappings=lambda: SimpleNamespace(
                one=lambda: {**row, "has_version": state.revision is not None}))
        if str(stmt) == DRIVER.VERSION:
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [state.revision]))
        assert str(stmt) in ("SET LOCAL lock_timeout = '3s'", "SET LOCAL statement_timeout = '90s'")
        return None

    connection.execute.side_effect = execute
    calls = []

    def invoke(config, revision):
        assert config.config_file_name is None
        assert config.get_main_option("sqlalchemy.url") is None
        assert config.attributes["connection"] is connection
        assert config.attributes["temce_attest_scratch_connection"](connection) is connection
        state.revision = revision
        calls.append(revision)

    monkeypatch.setattr(command, "upgrade", invoke)
    monkeypatch.setattr(command, "downgrade", invoke)
    monkeypatch.setitem(DRIVER.StepDriver._step.__globals__, "closure_fingerprint", lambda: "pinned")
    monkeypatch.setitem(DRIVER.StepDriver._step.__globals__, "fixture_check", Mock())
    return (DRIVER.StepDriver(target, approval, proof, approved_closure_sha256="pinned"),
            connection, row, calls, proof)


def test_driver_pins_0133_sequence_and_checks_each_same_session(simulated):
    driver, conn, _, calls, proof = simulated
    for operation, revision in GATE.MATRIX["stamp"][0]:
        assert driver.step(conn, proof) == (operation, revision)
    assert tuple(calls) == (GATE.STAMP[0], GATE.STAMP[1], GATE.STAMP[0], GATE.STAMP[1])
    fixture = DRIVER.StepDriver._step.__globals__["fixture_check"]
    assert [entry.args for entry in fixture.call_args_list] == [(conn, "stamp", i) for i in range(4)]
    conn.commit.assert_not_called()


def test_bad_nonce_halts_before_mutation_and_redacts(simulated):
    driver, conn, row, calls, proof = simulated
    sensitive = "private-fake-credential"
    row["nonce"] = sensitive
    with pytest.raises(DRIVER.ScratchError, match="step failed") as error:
        driver.step(conn, proof)
    assert sensitive not in str(error.value)
    assert not calls
    with pytest.raises(DRIVER.ScratchError, match="halted"):
        driver.step(conn, proof)


def test_ambient_or_wrong_database_rejected_before_even_sql(simulated, monkeypatch):
    driver, conn, _, calls, proof = simulated
    monkeypatch.setenv("DATABASE_URL", "pretend-secret")
    conn.engine.url = conn.engine.url.set(port=55461)
    with pytest.raises(DRIVER.ScratchError):
        driver.step(conn, proof)
    conn.execute.assert_not_called()
    assert not calls


def test_exact_microseconds_and_timezone_not_float():
    start = datetime(2026, 6, 5, tzinfo=ZoneInfo("UTC"))
    wanted = (None, Decimal("1780617600"), Decimal("1780617600.000001"), Decimal("1780617600.123456"))
    kind = "timestamp with time zone"
    rows = {z: [(kind, None, None)] + [
        (kind, value, start.replace(microsecond=i).astimezone(ZoneInfo(z)))
        for i, value in zip((0, 1, 123456), wanted[1:], strict=True)
    ] for z in DRIVER.ZONES}
    DRIVER.assert_stamp_rows(rows, wanted, upgraded=True)
    rows["UTC"][2] = (kind, float(wanted[2]), start)
    with pytest.raises(DRIVER.ScratchError, match="precision"):
        DRIVER.assert_stamp_rows(rows, wanted, upgraded=True)


def test_int_columns_exclude_bool_and_text():
    rows = [("integer", v) for v in (None, 0, 51, -2147483648, 2147483647)]
    DRIVER.assert_sector_rows(rows, upgraded=True)
    rows[1] = ("integer", False)
    with pytest.raises(DRIVER.ScratchError, match="sector"):
        DRIVER.assert_sector_rows(rows, upgraded=True)


def test_view_receipt_includes_exact_definition_counts_indexes_acl_population():
    before = {name: {"kind": kind, "definition": "fixture", "rows": 2, "indexes": ("stock-index",),
                         "acl": ("read",), "populated": True, "types": {"sector_id": "character varying"},
                         "comment": "receipt"} for name, kind in DRIVER.RELATIONS.items()}
    after = {name: {**row, "types": {"sector_id": "integer"}} for name, row in before.items()}
    DRIVER.assert_view_snapshots(before, after, column="sector_id", sql_type="integer")
    after["mv_latest_brsapi_symbol_snapshot"]["acl"] = ()
    with pytest.raises(DRIVER.ScratchError, match="contract"):
        DRIVER.assert_view_snapshots(before, after, column="sector_id", sql_type="integer")



def test_short_historical_ids_match_actual_migration_declarations():
    import ast

    found = {}
    for stem in GATE.PINS:
        path = DRIVER.ROOT / "migrations" / "versions" / f"{stem}.py"
        declarations = ast.parse(path.read_bytes()).body
        found[stem] = next(
            ast.literal_eval(decl.value) for decl in declarations if isinstance(decl, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "revision" for target in decl.targets)
        )
    assert set(found.values()) == {"0132", "0133", "0138", "0139", GATE.FRESH[1][1], GATE.HEAD}
    assert GATE.MATRIX["stamp"][0] == (
        ("upgrade", "0132"), ("upgrade", "0133"), ("downgrade", "0132"), ("upgrade", "0133")
    )


def test_changed_closure_stops_before_any_attestation_sql(simulated, monkeypatch):
    driver, conn, _, calls, proof = simulated
    monkeypatch.setitem(DRIVER.StepDriver._step.__globals__, "closure_fingerprint", lambda: "changed")
    with pytest.raises(DRIVER.ScratchError):
        driver.step(conn, proof)
    conn.execute.assert_not_called()
    assert not calls


def test_legacy_timestamp_roundtrip_is_varchar_with_exact_six_digits():
    expected = DRIVER.STAMP_EXPECTED
    rows = {zone: [("character varying", epoch, stamp) for epoch, stamp
                   in zip(expected, DRIVER.STAMP_VALUES, strict=True)] for zone in DRIVER.ZONES}
    DRIVER.assert_stamp_rows(rows, expected, upgraded=False)
    rows["UTC"][3] = ("character varying", expected[3], "2026-06-05 00:00:00.123455")
    with pytest.raises(DRIVER.ScratchError, match="text round trip"):
        DRIVER.assert_stamp_rows(rows, expected, upgraded=False)


@pytest.mark.parametrize("url_driver", ["postgresql", "postgresql+psycopg", "postgresql+asyncpg"])
def test_unapproved_url_dialect_is_not_a_scratch_target(simulated, url_driver):
    driver, conn, _, calls, proof = simulated
    conn.engine.url = conn.engine.url.set(drivername=url_driver)
    with pytest.raises(DRIVER.ScratchError, match="step failed"):
        driver.step(conn, proof)
    conn.execute.assert_not_called()
    assert not calls


@pytest.mark.parametrize("drift", ["dialect", "raw_type", "hostaddr", "dsn_user", "options", "autocommit", "pool"])
def test_checkout_must_match_pinned_driver_and_broker_target(simulated, drift):
    driver, conn, _, calls, proof = simulated
    raw = conn.connection.driver_connection
    if drift == "dialect":
        conn.dialect = SimpleNamespace(driver="psycopg2")
    elif drift == "raw_type":
        conn.connection.driver_connection = object()
    elif drift == "hostaddr":
        raw.get_dsn_parameters = Mock(return_value={**raw.get_dsn_parameters(), "hostaddr": "127.0.0.2"})
    elif drift == "dsn_user":
        raw.get_dsn_parameters = Mock(return_value={**raw.get_dsn_parameters(), "user": "postgres"})
    elif drift == "options":
        raw.get_dsn_parameters = Mock(return_value={**raw.get_dsn_parameters(), "options": "fixture"})
    elif drift == "autocommit":
        raw.autocommit = True
    else:
        conn.engine.pool = object()
    with pytest.raises(DRIVER.ScratchError, match="step failed"):
        driver.step(conn, proof)
    conn.execute.assert_not_called()
    assert not calls


def test_alembic_cannot_replace_physical_checkout_between_guards(simulated, monkeypatch):
    from alembic import command

    driver, conn, _, calls, proof = simulated

    def swap_before_attestation(config, _rev):
        conn.connection.driver_connection = type(conn.connection.driver_connection)()
        config.attributes["temce_attest_scratch_connection"](conn)

    monkeypatch.setattr(command, "upgrade", swap_before_attestation)
    with pytest.raises(DRIVER.ScratchError, match="step failed"):
        driver.step(conn, proof)
    conn.execute.assert_not_called()
    assert not calls
