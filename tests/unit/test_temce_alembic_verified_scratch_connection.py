"""Regression of the real Alembic env.py with offline fakes (no settings or dial)."""
import runpy
import sys
from contextlib import nullcontext
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import alembic
import pytest
from sqlalchemy.engine import Connection

ENV = Path(__file__).resolve().parents[2] / "migrations" / "env.py"
MODE = "temce_verified_scratch"
ATTEST = "temce_attest_scratch_connection"


@pytest.fixture
def rehearsal(monkeypatch):
    connection = Mock(spec=Connection)
    connection.closed = False
    connection.invalidated = False
    connection.dialect = SimpleNamespace(name="postgresql", is_async=False)
    connection.in_transaction.return_value = True
    connection.connection = SimpleNamespace(driver_connection=object())
    attester = Mock(return_value=connection)
    seen = []
    config = SimpleNamespace(config_file_name="must-not-open-legacy.ini", attributes={
        MODE: True, "connection": connection, ATTEST: attester,
    })
    ctx = ModuleType("alembic.context")
    ctx.config = config
    ctx.is_offline_mode = lambda: False
    ctx.begin_transaction = nullcontext
    ctx.configure = Mock(side_effect=lambda **kw: seen.append(("configure", kw["connection"])))
    ctx.run_migrations = Mock(side_effect=lambda: seen.append(("run", None)))

    def module(name, **attrs):
        stub = ModuleType(name)
        stub.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, stub)

    def forbidden(*args, **kwargs):
        pytest.fail("ambient settings, logging config, or engine factory reached")

    class NoSettings(ModuleType):
        def __getattr__(self, name):
            if name == "settings":
                forbidden()
            raise AttributeError(name)

    monkeypatch.setitem(sys.modules, "core.config", NoSettings("core.config"))
    monkeypatch.setitem(sys.modules, "alembic.context", ctx)
    import logging.config

    import sqlalchemy
    import sqlalchemy.ext.asyncio

    monkeypatch.setattr(alembic, "context", ctx)
    monkeypatch.setattr(logging.config, "fileConfig", forbidden)
    monkeypatch.setattr(sqlalchemy, "create_engine", forbidden)
    monkeypatch.setattr(sqlalchemy.ext.asyncio, "create_async_engine", forbidden)
    monkeypatch.setattr(connection, "commit", forbidden)
    monkeypatch.setattr(connection, "rollback", forbidden)
    monkeypatch.setattr(connection, "close", forbidden)
    module("migrations.target_metadata", TARGET_METADATA=object())
    module("migrations.alembic_compat",
           ensure_alembic_version_width=lambda conn: seen.append(("widen", conn)),
           install_existing_runtime_column_add_compat=lambda: None,
           install_existing_runtime_index_create_compat=lambda: None,
           install_existing_runtime_table_create_compat=lambda: None)
    module("migrations.offline_schema_probe", install_legacy_execute_compat=lambda: None)
    return config, ctx, connection, attester, seen


def run():
    runpy.run_path(str(ENV))


def test_verified_object_is_alembic_bind_and_caller_owns_lifetime(rehearsal):
    _, _, conn, attest, seen = rehearsal
    attest.side_effect = lambda supplied: (seen.append(("attest", supplied)) or supplied)
    run()
    assert seen == [("attest", conn), ("widen", conn), ("configure", conn), ("run", None)]
    attest.assert_called_once_with(conn)


@pytest.mark.parametrize("invalid", ["no_attester", "no_connection", "no_mode", "false_mode",
                                     "offline", "other_return", "failed_attestation",
                                     "invalidated", "ended_transaction", "nonpostgresql",
                                     "changed_physical_connection"])
def test_invalid_supplied_mode_never_reaches_mutation_or_legacy(rehearsal, invalid):
    config, ctx, conn, attest, seen = rehearsal
    if invalid == "no_attester":
        del config.attributes[ATTEST]
    elif invalid == "no_connection":
        del config.attributes["connection"]
    elif invalid == "no_mode":
        del config.attributes[MODE]
    elif invalid == "false_mode":
        config.attributes[MODE] = False
    elif invalid == "offline":
        ctx.is_offline_mode = lambda: True
    elif invalid == "invalidated":
        conn.invalidated = True
    elif invalid == "ended_transaction":
        conn.in_transaction.return_value = False
    elif invalid == "nonpostgresql":
        conn.dialect.name = "sqlite"
    elif invalid == "other_return":
        attest.return_value = object()
    elif invalid == "failed_attestation":
        attest.side_effect = ValueError("do not print this private nonce")
    elif invalid == "changed_physical_connection":
        def change(supplied):
            conn.connection = object()
            return supplied
        attest.side_effect = change
    with pytest.raises(RuntimeError, match="scratch") as error:
        run()
    assert "private nonce" not in str(error.value)
    assert not seen



def test_legacy_sqlite_flow_unchanged_without_scratch_attributes(rehearsal, monkeypatch):
    import logging.config

    import sqlalchemy

    config, _, conn, attest, seen = rehearsal
    config.attributes.clear()
    core_stub = ModuleType("core.config")
    core_stub.settings = SimpleNamespace(database_url="sqlite:///fake")
    monkeypatch.setitem(sys.modules, "core.config", core_stub)
    monkeypatch.setattr(logging.config, "fileConfig", lambda path: seen.append(("logging", path)))
    connect = Mock(return_value=nullcontext(conn))
    create = Mock(return_value=SimpleNamespace(connect=connect))
    monkeypatch.setattr(sqlalchemy, "create_engine", create)
    mock_commit = Mock()
    monkeypatch.setattr(conn, "commit", mock_commit)
    run()
    assert create.call_args.args == ("sqlite:///fake",)
    assert seen == [("logging", config.config_file_name), ("widen", conn),
                    ("configure", conn), ("run", None)]
    attest.assert_not_called()
    mock_commit.assert_called_once_with()


def test_actual_offline_gate_validates_identity_before_bind(rehearsal, monkeypatch):
    from dataclasses import replace

    # The scripts package initializer imports core.config; load only the standalone gate.
    gate_path = ENV.parents[1] / "scripts" / "temce_migration_scratch_gate_20261208.py"
    gate = SimpleNamespace(**runpy.run_path(str(gate_path)))

    _, _, conn, attest, seen = rehearsal
    approval = gate.new_approval(suite="fresh", owner_approval=True)
    data_dir = gate.SCRATCH_BASE / approval.instance / "pgdata"
    target = gate.Target(gate.HOST, gate.PORT, data_dir, "temce_scratch_" + approval.instance,
                         "scratch_" + approval.instance, approval.nonce)
    identity = gate.SqlIdentity(gate.HOST, gate.PORT, data_dir, target.database, target.role,
                                target.role, approval.nonce, "7824460904813601019")
    monkeypatch.setitem(gate.validate_target.__globals__, "_safe_existing_dir", Mock())

    def check(supplied):
        assert supplied is conn
        gate.validate_step(target, approval, suite="fresh", step=0, operation="upgrade",
                           revision=gate.HEAD, sql_identity=identity,
                           expected_system_identifier="7824460904813601019")
        return supplied

    attest.side_effect = check
    valid_identity = identity
    identity = replace(identity, protected_nonce="")
    with pytest.raises(RuntimeError, match="attestation failed"):
        run()
    assert not seen
    identity = valid_identity
    run()
    assert seen == [("widen", conn), ("configure", conn), ("run", None)]


def test_alembic_rejects_if_physical_driver_changes_during_attestation(rehearsal):
    _, _, conn, attest, seen = rehearsal

    def change(supplied):
        conn.connection.driver_connection = object()
        return supplied

    attest.side_effect = change
    with pytest.raises(RuntimeError, match="scratch.*changed"):
        run()
    assert not seen
