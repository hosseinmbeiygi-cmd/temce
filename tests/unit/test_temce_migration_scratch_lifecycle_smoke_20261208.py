"""Validate the lifecycle opt-in and failure boundaries with no native launches."""
from __future__ import annotations

import json
import runpy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

MOD = SimpleNamespace(**runpy.run_path(str(
    Path(__file__).resolve().parents[2] / "scripts" / "temce_migration_scratch_lifecycle_smoke_20261208.py"
)))
HASH = "a" * 64
PRIVATE_FIXTURE = "not-for-receipt"


@pytest.fixture
def rig(monkeypatch):
    driver = MOD.LIFECYCLE.DRIVER
    monkeypatch.setattr(driver, "closure_fingerprint", lambda: HASH)
    monkeypatch.setattr(driver, "_exe", Mock())
    monkeypatch.setattr(MOD.GATE, "matrix_plan", Mock())
    backend = Mock()
    backend.listeners.return_value = ()
    lifecycle = Mock()
    kwargs = {
        "_windows": Mock(return_value=backend),
        "_supervisor": Mock(return_value=lifecycle),
        "_resource_check": Mock(return_value=(MOD.MIN_C_DISK_FREE, MOD.MIN_RAM_AVAILABLE)),
        "_identity_check": Mock(),
        "_base_check": Mock(return_value="base_created_verified"),
    }
    return backend, lifecycle, kwargs


def test_no_optin_or_invalid_checksum_never_reads_preflight(rig):
    _, _, kwargs = rig
    result = MOD.run_lifecycle(HASH, **kwargs)
    assert result["failure"] == "explicit_owned_lifecycle_opt_in_required"
    result = MOD.run_lifecycle(PRIVATE_FIXTURE, execute_owned_lifecycle=True, **kwargs)
    assert result["failure"] == "audited_closure_sha256_required"
    kwargs["_windows"].assert_not_called()
    assert PRIVATE_FIXTURE not in json.dumps(result)


def test_closure_mismatch_never_creates_base_or_native_object(rig):
    _, _, kwargs = rig
    result = MOD.run_lifecycle("b" * 64, execute_owned_lifecycle=True, **kwargs)
    kwargs["_windows"].assert_not_called()
    assert result["failure"] == "audited_closure_mismatch"


@pytest.mark.parametrize("blocker", ["used_port", "disk", "ram", "own_identity"])
def test_native_preflight_blocks_before_directory_or_init(rig, blocker):
    backend, lifecycle, kwargs = rig
    if blocker == "used_port":
        backend.listeners.return_value = ((MOD.GATE.HOST, 12345),)
    elif blocker == "disk":
        kwargs["_resource_check"].return_value = (MOD.MIN_C_DISK_FREE - 1, MOD.MIN_RAM_AVAILABLE)
    elif blocker == "ram":
        kwargs["_resource_check"].return_value = (MOD.MIN_C_DISK_FREE, MOD.MIN_RAM_AVAILABLE - 1)
    else:
        kwargs["_identity_check"].side_effect = RuntimeError(PRIVATE_FIXTURE)
    result = MOD.run_lifecycle(HASH, execute_owned_lifecycle=True, **kwargs)
    assert result["status"] == "blocked"
    assert result["verified"] == []
    assert PRIVATE_FIXTURE not in json.dumps(result)
    kwargs["_base_check"].assert_not_called()
    lifecycle.initialize.assert_not_called()
    backend.release.assert_called_once()


def test_success_calls_only_the_three_lifecycle_methods_in_order(rig):
    backend, lifecycle, kwargs = rig
    result = MOD.run_lifecycle(HASH, execute_owned_lifecycle=True, **kwargs)
    assert [m[0] for m in lifecycle.method_calls] == ["initialize", "start", "stop"]
    args, supplied = kwargs["_supervisor"].call_args
    target, approval = args
    assert target.data_dir == MOD.BASE / approval.instance / "pgdata"
    assert target.host == "127.0.0.1" and target.port == 55873
    assert supplied == {"approved_closure_sha256": HASH, "runtime_cleared": True, "_backend": backend}
    assert result["status"] == "passed"
    assert result["verified"] == [
        "preflight", "init_process_containment_verified", "base_created_verified", "fresh_scram_init_complete",
        "owned_scratch_listener_confirmed", "owned_scratch_clean_shutdown",
    ]
    assert not any(result[k] for k in ("database_connected", "sql_executed", "migration_executed",
                                       "extension_preloaded"))
    encoded = json.dumps(result)
    assert approval.password not in encoded and approval.nonce not in encoded


def test_failed_init_stays_unverified_and_does_not_force_stop(rig):
    _, lifecycle, kwargs = rig
    lifecycle.initialize.side_effect = RuntimeError(PRIVATE_FIXTURE)
    result = MOD.run_lifecycle(HASH, execute_owned_lifecycle=True, **kwargs)
    assert result["failure"] == "scratch_initialize_unconfirmed"
    lifecycle.stop.assert_not_called()
    assert PRIVATE_FIXTURE not in json.dumps(result)


@pytest.mark.parametrize("after", [False, True])
def test_start_or_shutdown_failure_calls_only_retained_stop_without_fallback(rig, after):
    _, lifecycle, kwargs = rig
    if after:
        lifecycle.stop.side_effect = RuntimeError(PRIVATE_FIXTURE)
    else:
        lifecycle.start.side_effect = RuntimeError(PRIVATE_FIXTURE)
    result = MOD.run_lifecycle(HASH, execute_owned_lifecycle=True, **kwargs)
    assert result["status"] == "blocked"
    assert result["failure"] in {"owned_scratch_listener_unconfirmed", "clean_shutdown_not_confirmed"}
    assert PRIVATE_FIXTURE not in json.dumps(result)
    lifecycle.stop.assert_called_once()
    assert [m[0] for m in lifecycle.method_calls] == ["initialize", "start", "stop"]
    if after:
        assert result["shutdown"] == "unconfirmed_no_fallback"


@pytest.mark.parametrize("existing", [False, True])
def test_exact_root_security_creation_never_changes_existing_acl(monkeypatch, tmp_path, existing):
    base = tmp_path / "MigrationScratch"
    if existing:
       base.mkdir()
    monkeypatch.setitem(MOD._secure_base.__globals__, "BASE", base)
    monkeypatch.setattr(MOD.GATE, "SCRATCH_BASE", base)
    backend = Mock()
    backend._owner = "OWNER"
    backend._sec.ConvertSidToStringSid.return_value = "S-1-5-21-42"
    attrs = SimpleNamespace()
    backend._sec.SECURITY_ATTRIBUTES.return_value = attrs
    result = MOD._secure_base(backend)
    backend._hold_dir.assert_called_once_with(base)
    if existing:
        backend._file.CreateDirectory.assert_not_called()
        assert result == "base_preexisting_verified"
    else:
        backend._file.CreateDirectory.assert_called_once_with(str(base), attrs)
        backend._sec.ConvertStringSecurityDescriptorToSecurityDescriptor.assert_called_once_with(
            "O:S-1-5-21-42D:P(A;OICI;FA;;;S-1-5-21-42)(A;OICI;FA;;;SY)", 1
        )
        assert not attrs.bInheritHandle
        assert result == "base_created_verified"


def test_existing_unverified_acl_is_not_changed_or_recreated(monkeypatch, tmp_path):
    base = tmp_path / "MigrationScratch"
    base.mkdir()
    monkeypatch.setitem(MOD._secure_base.__globals__, "BASE", base)
    monkeypatch.setattr(MOD.GATE, "SCRATCH_BASE", base)
    backend = Mock()
    backend._hold_dir.side_effect = MOD.SmokeError("acl mismatch")
    with pytest.raises(MOD.SmokeError, match="acl mismatch"):
        MOD._secure_base(backend)
    backend._file.CreateDirectory.assert_not_called()


def test_cli_rejects_unavailable_flags_without_echoing_values(capsys):
    with pytest.raises(SystemExit) as error:
        MOD.main(["--password", PRIVATE_FIXTURE])
    assert error.value.code == 2
    assert PRIVATE_FIXTURE not in capsys.readouterr().err


@pytest.mark.parametrize("stage, expected", [
    ("prepare_directories", "prepare_directories"),
    ("launch_initdb", "launch_initdb"),
    ("communicate_initdb", "communicate_initdb"),
    ("verify_control", "verify_control"),
    (PRIVATE_FIXTURE, None),
])
def test_init_failure_receipt_includes_only_fixed_stage(rig, stage, expected):
    _, lifecycle, kwargs = rig
    lifecycle.initialization_stage = stage
    lifecycle.initialize.side_effect = RuntimeError(PRIVATE_FIXTURE)
    result = MOD.run_lifecycle(HASH, execute_owned_lifecycle=True, **kwargs)
    assert result.get("initialization_stage") == expected
    assert PRIVATE_FIXTURE not in json.dumps(result)

def test_uncontained_init_cannot_even_allocate_a_new_instance(rig):
    backend, lifecycle, kwargs = rig
    backend.require_initialization_containment.side_effect = RuntimeError(PRIVATE_FIXTURE)
    result = MOD.run_lifecycle(HASH, execute_owned_lifecycle=True, **kwargs)
    assert result["status"] == "blocked"
    assert result["failure"] == "init_process_containment_unavailable"
    assert "scratch_instance" not in result and PRIVATE_FIXTURE not in json.dumps(result)
    backend.require_initialization_containment.assert_called_once()
    kwargs["_base_check"].assert_not_called()
    lifecycle.initialize.assert_not_called()
