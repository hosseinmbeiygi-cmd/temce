"""Offline regression tests; no server, launcher, driver or ambient configuration."""
import socket
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from scripts import temce_migration_scratch_gate_20261208 as gate


@pytest.fixture(autouse=True)
def no_io_escape(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("network or subprocess called")
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)


@pytest.fixture
def scratch(tmp_path):
    approval = gate.new_approval(suite="fresh", owner_approval=True)
    data = tmp_path / approval.instance / "pgdata"
    data.mkdir(parents=True)
    target = gate.Target(gate.HOST, gate.PORT, data, "temce_scratch_" + approval.instance,
                         "scratch_" + approval.instance, approval.nonce)
    ident = gate.SqlIdentity(gate.HOST, gate.PORT, data, target.database, target.role,
                             target.role, approval.nonce, "7824460904813601019")
    return tmp_path, approval, target, ident


def check(scratch, *, target=None, sql_identity=..., **updates):
    base, approval, default, ident = scratch
    args = {
        "suite": "fresh", "step": 0, "operation": "upgrade", "revision": gate.HEAD,
        "sql_identity": ident if sql_identity is ... else sql_identity,
        "expected_system_identifier": "7824460904813601019", "scratch_base": base,
    }
    args.update(updates)
    gate.validate_step(target or default, approval, **args)


def test_exact_proposal_validates_without_dispatch(scratch):
    check(scratch)


@pytest.mark.parametrize("fields", [
    {"port": 5432}, {"port": 55461}, {"port": "55873"}, {"port": 55873.0},
    {"host": "localhost"}, {"host": "::1"}, {"host": "192.168.0.1"},
    {"host": "127.0.0.2"}, {"database": "temce"}, {"role": "postgres"},
    {"data_dir": Path(r"G:\\restore")}, {"nonce": ""}, {"nonce": "f" * 64},
])
def test_invalid_target_fails(scratch, fields):
    with pytest.raises(gate.GateError):
        check(scratch, target=replace(scratch[2], **fields))


def test_no_approved_bootstrap_credential(scratch):
    base, approval, target, _ = scratch
    with pytest.raises(gate.GateError):
        gate.new_approval(suite="fresh")
    with pytest.raises(gate.GateError):
        gate.validate_target(target, replace(approval, password=""), scratch_base=base)
    with pytest.raises(gate.GateError):
        gate.validate_target(target, replace(approval, instance=""), scratch_base=base)


def test_lexical_exact_link_rejected(scratch, tmp_path):
    base, approval, target, _ = scratch
    real = tmp_path / "other"
    real.mkdir()
    target.data_dir.rmdir()  # Empty test directory, never a database.
    try:
        target.data_dir.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("host denies creation of a directory symlink")
    with pytest.raises(gate.GateError, match="link"):
        gate.validate_target(target, approval, scratch_base=base)


def test_windows_reparse_bit(scratch, monkeypatch):
    base, approval, target, _ = scratch
    original = Path.lstat

    def reparse(path):
        value = original(path)
        if path == target.data_dir.parent:
            return type("FakeStatus", (), {"st_mode": value.st_mode, "st_file_attributes": 0x400})()
        return value

    monkeypatch.setattr(Path, "lstat", reparse)
    with pytest.raises(gate.GateError, match="reparse"):
        gate.validate_target(target, approval, scratch_base=base)


@pytest.mark.parametrize("updates", [
    {"step": -1}, {"step": True}, {"step": 2}, {"suite": "unknown"}, {"operation": "drop"},
    {"operation": "stamp"}, {"operation": "downgrade", "revision": "base"},
    {"revision": "head"}, {"revision": "0195; DROP DATABASE temce"}, {"sql_identity": None},
    {"expected_system_identifier": ""},
])
def test_no_unapproved_operation(scratch, updates):
    with pytest.raises(gate.GateError):
        check(scratch, **updates)


@pytest.mark.parametrize("fields", [
    {"host": "localhost"}, {"port": 5432}, {"data_dir": Path(r"G:\\restore")},
    {"database": "temce"}, {"effective_role": "postgres"}, {"session_role": "postgres"},
    {"protected_nonce": None}, {"protected_nonce": "a" * 64}, {"system_identifier": "1"},
])
def test_sql_identity_must_agree_before_any_use(scratch, fields):
    with pytest.raises(gate.GateError, match="SQL scratch identity mismatch"):
        check(scratch, sql_identity=replace(scratch[3], **fields))


def test_hostile_dotenv_and_env_ignored_and_credentials_not_printed(scratch, monkeypatch, capsys):
    root = Path(gate.__file__).resolve().parents[1]
    tmp, approval, target, ident = scratch
    (tmp / ".env").write_text("DATABASE_URL=production-secret", encoding="utf-8")
    monkeypatch.chdir(tmp)
    monkeypatch.setenv("DATABASE_URL", "injected-production-secret")
    original = Path.read_bytes

    def pinned_reads_only(path):
        assert path.parent == root / "migrations" / "versions"
        assert path.stem in gate.PINS
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", pinned_reads_only)
    assert gate.main(["plan"]) == 0
    out = capsys.readouterr()
    assert "disabled" in out.out
    assert gate.HEAD in out.out
    for private in (approval.password, approval.nonce, "production-secret"):
        assert private not in out.out + out.err + repr(approval) + repr(target) + repr(ident)
    with pytest.raises(SystemExit, match="2"):
        gate.main(["run", approval.password])
    assert approval.password not in capsys.readouterr().err


def test_rejects_migration_hash_drift(monkeypatch):
    monkeypatch.setattr(Path, "read_bytes", lambda path: b"drift")
    with pytest.raises(gate.GateError, match="differs"):
        gate.matrix_plan(Path("."))

