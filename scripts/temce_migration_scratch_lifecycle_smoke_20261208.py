"""Explicit opt-in scratch lifecycle only: no PostgreSQL SQL, extension, or migration."""
from __future__ import annotations

import argparse
import ctypes
import hmac
import json
import os
import re
import runpy
import shutil
from pathlib import Path
from types import SimpleNamespace

LIFECYCLE = SimpleNamespace(**runpy.run_path(str(Path(__file__).with_name(
    "temce_migration_scratch_supervisor_20261208.py"
))))
GATE = LIFECYCLE.GATE
MIN_C_DISK_FREE = 16 * 1024**3
MIN_RAM_AVAILABLE = 2 * 1024**3
BASE = Path(r"C:\Users\Iran\AppData\Local\TEMCE\MigrationScratch")
SCOPE = "native-postgresql18-lifecycle-only"
_INIT_STAGES = (
    "verify_init_inputs", "prepare_directories", "verify_launch_plan",
    "launch_initdb", "communicate_initdb", "verify_control",
)


class SmokeError(RuntimeError):
    """Fixed message suitable for a private, credential-free receipt."""


def _resources() -> tuple[int, int]:
    from ctypes import wintypes

    if os.name != "nt" or BASE.anchor.lower() != "c:\\":
        raise SmokeError("wrong_computer_or_drive")

    class Memory(ctypes.Structure):
        _fields_ = [
            ("length", wintypes.DWORD), ("load", wintypes.DWORD),
            *[(name, ctypes.c_uint64) for name in (
                "total_phys", "avail_phys", "total_page", "avail_page",
                "total_virtual", "avail_virtual", "extended_virtual",
            )],
        ]

    status = Memory()
    status.length = ctypes.sizeof(status)
    query = ctypes.WinDLL("kernel32", use_last_error=True).GlobalMemoryStatusEx
    query.argtypes = [ctypes.POINTER(Memory)]
    query.restype = wintypes.BOOL
    if not query(ctypes.byref(status)):
        raise SmokeError("memory_headroom_unknown")
    return shutil.disk_usage(BASE.anchor).free, status.avail_phys


def _own_identity(backend) -> None:
    handle = backend._api.GetCurrentProcess()
    observed_pid, created, image = backend.facts(SimpleNamespace(_handle=handle))
    if observed_pid != os.getpid() or created <= 0 or not image.is_absolute():
        raise SmokeError("own_process_identity_unavailable")
    sec = backend._sec
    token = sec.OpenProcessToken(handle, backend._con.TOKEN_QUERY)
    try:
        owner = sec.GetTokenInformation(token, sec.TokenUser)[0]
        if sec.GetTokenInformation(token, sec.TokenElevation):
            raise SmokeError("elevated_token_blocked")
    finally:
        token.Close()
    system = sec.CreateWellKnownSid(sec.WinLocalSystemSid, None)
    if system == owner:
        raise SmokeError("system_account_blocked")
    backend._owner, backend._system_sid = owner, system


def _secure_base(backend) -> str:
    """Create only the one literal absent leaf, atomically with a private DACL."""
    if GATE.SCRATCH_BASE != BASE:
        raise SmokeError("scratch_base_not_literal")
    GATE._safe_existing_dir(BASE.parent)
    try:
        BASE.lstat()
    except FileNotFoundError:
        sec = backend._sec
        sid_text = sec.ConvertSidToStringSid(backend._owner)
        sd = sec.ConvertStringSecurityDescriptorToSecurityDescriptor(
            "O:" + sid_text + "D:P(A;OICI;FA;;;" + sid_text + ")(A;OICI;FA;;;SY)", 1
        )
        attrs = sec.SECURITY_ATTRIBUTES()
        attrs.SECURITY_DESCRIPTOR = sd
        attrs.bInheritHandle = False
        backend._file.CreateDirectory(str(BASE), attrs)
        state = "base_created"
    else:
        state = "base_preexisting"
    # Open the existing leaf without allowing a rename/replacement; verify
    # owner and protected owner/System-only DACL without changing either.
    backend._hold_dir(BASE)
    return state + "_verified"


def run_lifecycle(approved_closure_sha256: str, *, execute_owned_lifecycle=False,
                  _windows=None, _supervisor=None, _resource_check=None,
                  _identity_check=None, _base_check=None) -> dict:
    """One explicit scratch-local lifecycle; test injection never available via CLI."""
    receipt = {"scope": SCOPE, "status": "blocked", "verified": [],
               "database_connected": False, "sql_executed": False,
               "migration_executed": False, "extension_preloaded": False}
    if execute_owned_lifecycle is not True:
        return {**receipt, "failure": "explicit_owned_lifecycle_opt_in_required"}
    if (not isinstance(approved_closure_sha256, str)
            or not re.fullmatch(r"[0-9a-f]{64}", approved_closure_sha256)):
        return {**receipt, "failure": "audited_closure_sha256_required"}

    backend = supervisor = None
    attempted_start = False
    failure = "offline_preflight_failed"
    try:
        actual = LIFECYCLE.DRIVER.closure_fingerprint()
        if not hmac.compare_digest(approved_closure_sha256, actual):
            return {**receipt, "failure": "audited_closure_mismatch"}
        GATE.matrix_plan(LIFECYCLE.DRIVER.ROOT)
        backend = (_windows or LIFECYCLE._Windows)()
        (_identity_check or _own_identity)(backend)
        disk, ram = (_resource_check or _resources)()
        if disk < MIN_C_DISK_FREE or ram < MIN_RAM_AVAILABLE:
            return {**receipt, "failure": "c_disk_or_available_memory_below_floor"}
        if backend.listeners():
            return {**receipt, "failure": "scratch_ipv4_port_already_bound"}
        # Pins only; no launch or live process lookup.
        for name in LIFECYCLE.DRIVER.BIN_HASH:
            LIFECYCLE.DRIVER._exe(name)
        receipt["verified"].append("preflight")

        failure = "init_process_containment_unavailable"
        backend.require_initialization_containment()
        receipt["verified"].append("init_process_containment_verified")

        failure = "private_scratch_base_unavailable"
        receipt["verified"].append((_base_check or _secure_base)(backend))
        approval = GATE.new_approval(suite="stamp", owner_approval=True)
        receipt["scratch_instance"] = approval.instance
        target = GATE.Target(GATE.HOST, GATE.PORT, BASE / approval.instance / "pgdata",
                             "temce_scratch_" + approval.instance, "scratch_" + approval.instance,
                             approval.nonce)
        failure = "scratch_initialize_unconfirmed"
        supervisor = (_supervisor or LIFECYCLE.Supervisor)(
            target, approval, approved_closure_sha256=approved_closure_sha256,
            runtime_cleared=True, _backend=backend,
        )
        supervisor.initialize()
        receipt["verified"].append("fresh_scram_init_complete")
        failure = "owned_scratch_listener_unconfirmed"
        attempted_start = True
        supervisor.start()
        receipt["verified"].append("owned_scratch_listener_confirmed")
        failure = ""
    except (Exception, KeyboardInterrupt):
        # A fixed stage is safe; exception strings and subprocess output are not.
        if failure == "scratch_initialize_unconfirmed" and supervisor is not None:
            stage = getattr(supervisor, "initialization_stage", None)
            if type(stage) is str and stage in _INIT_STAGES:
                receipt["initialization_stage"] = stage
    finally:
        if attempted_start:
            try:
                supervisor.stop()
                receipt["verified"].append("owned_scratch_clean_shutdown")
            except (Exception, KeyboardInterrupt):
                receipt["shutdown"] = "unconfirmed_no_fallback"
                failure = failure or "clean_shutdown_not_confirmed"
        elif supervisor is None and backend is not None:
            try:
                backend.release()
            except Exception:
                failure = failure or "preflight_handle_release_unconfirmed"
    if failure:
        return {**receipt, "failure": failure}
    return {**receipt, "status": "passed"}


class _Parser(argparse.ArgumentParser):
    def error(self, _message):
        self.exit(2, "Only explicit scratch lifecycle opt-in and audited SHA-256 are accepted.\n")


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--execute-owned-lifecycle", action="store_true")
    parser.add_argument("--approved-closure-sha256", default="")
    args = parser.parse_args(argv)
    result = run_lifecycle(args.approved_closure_sha256,
                           execute_owned_lifecycle=args.execute_owned_lifecycle)
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result["status"] == "passed" else 2


if __name__ == "__main__":
    raise SystemExit(main())

