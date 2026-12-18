"""Single-use Windows lifecycle for the separately attested TEMCE scratch driver.

No CLI, auto-run, database connector, cleanup, persistent credential, PID lookup,
or production path. This module has not been exercised against native PostgreSQL.
"""
from __future__ import annotations

import hmac
import os
import re
import runpy
import secrets
import stat
import struct
import subprocess
import threading
import time
from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

DRIVER = SimpleNamespace(**runpy.run_path(str(Path(__file__).with_name(
    "temce_migration_scratch_driver_20261208.py"
))))
GATE = DRIVER.GATE
INIT_SECONDS = 120
LISTEN_SECONDS = 30
STOP_SECONDS = 30
CONTROL_BYTES = 8192
CONTROL_VERSION = 1800
CONTROL_SHUTDOWN = 1


class SupervisorError(RuntimeError):
    """Fixed public messages only; child, SQL and native errors are not printed."""


def _require_shape(target, approval) -> None:
    """Validate the target before even creating a directory."""
    if (not isinstance(approval, GATE.Approval) or not isinstance(target, GATE.Target)
            or not isinstance(approval.suite, str) or approval.suite not in GATE.MATRIX
            or not isinstance(approval.instance, str)
            or not re.fullmatch(r"[0-9a-f]{16}", approval.instance)
            or (target.host, target.port) != (GATE.HOST, GATE.PORT)
            or type(target.port) is not int
            or target.data_dir != GATE.SCRATCH_BASE / approval.instance / "pgdata"
            or target.database != "temce_scratch_" + approval.instance
            or target.role != "scratch_" + approval.instance
            or not isinstance(approval.nonce, str) or not re.fullmatch(r"[0-9a-f]{64}", approval.nonce)
            or not isinstance(target.nonce, str) or not re.fullmatch(r"[0-9a-f]{64}", target.nonce)
            or not hmac.compare_digest(target.nonce, approval.nonce)
            or not isinstance(approval.password, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{43}", approval.password)):
        raise SupervisorError("invalid dedicated scratch target")


def _control_fields(raw: bytes) -> tuple[str, int]:
    if len(raw) != CONTROL_BYTES:
        raise SupervisorError("scratch control file length invalid")
    system_id, control_format, catalog, state = struct.unpack_from("<QIII", raw)
    if not system_id or control_format != CONTROL_VERSION or not 202000000 < catalog < 203000000 or state > 6:
        raise SupervisorError("scratch control header is not PostgreSQL 18")
    return str(system_id), state


def _cold_control(target) -> tuple[str, int]:
    path = target.data_dir / "global" / "pg_control"
    GATE._safe_existing_dir(path.parent)
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & 0x400):
        raise SupervisorError("scratch control file is unsafe")
    with path.open("rb") as stream:
        return _control_fields(stream.read(CONTROL_BYTES + 1))


class Supervisor:
    """One target, native child and driver. No reuse after an ambiguous failure.

    A caller must obtain actual owner approval and an independent I/O clearance;
    runtime_cleared is an explicit interlock, not proof of that authorization.
    """
    def __init__(self, target, approval, *, approved_closure_sha256: str,
                 runtime_cleared: bool = False, _backend=None):
        if runtime_cleared is not True:
            raise SupervisorError("independent scratch runtime clearance required")
        _require_shape(target, approval)
        if (not isinstance(approved_closure_sha256, str)
                or not re.fullmatch(r"[0-9a-f]{64}", approved_closure_sha256)):
            raise SupervisorError("independently approved migration closure required")
        self.target, self._approval = target, approval
        self._closure = approved_closure_sha256
        # The future lower-privilege migration role must not be able to log in
        # as initdb's bootstrap superuser using its own driver credential.
        self._bootstrap_password = secrets.token_urlsafe(32)
        if hmac.compare_digest(self._bootstrap_password, approval.password):
            raise SupervisorError("scratch credentials are not distinct")
        self._backend = _backend if _backend is not None else _Windows()
        self._lock = threading.Lock()
        self._phase = "new"
        self.initialization_stage = "verify_init_inputs"
        self._init = None
        self._child = None
        self._started = None
        self._driver = None
        self._system_id = None

    def initialize(self) -> None:
        with self._lock:
            if self._phase != "new":
                raise SupervisorError("scratch initialization is single-use")
            self._phase = "failed"
            try:
                if not hmac.compare_digest(self._closure, DRIVER.closure_fingerprint()):
                    raise SupervisorError("scratch closure mismatch")
                GATE.matrix_plan(DRIVER.ROOT)
                self.initialization_stage = "prepare_directories"
                self._backend.prepare(self.target, self._approval)
                self.initialization_stage = "verify_launch_plan"
                args = DRIVER.native_plan(self.target, self._approval, phase="init")
                if self._backend.listeners():
                    raise SupervisorError("scratch port already in use")
                self.initialization_stage = "launch_initdb"
                self._init = self._backend.spawn("init", (*args, "--no-clean", "--no-instructions"))
                self.initialization_stage = "communicate_initdb"
                # No shell, argv, file, env, captured output or terminal input for the password.
                pw_line = self._bootstrap_password.encode("ascii") + b"\n"
                result = self._backend.initialize(self._init, pw_line * 2, INIT_SECONDS)
                if result != 0:
                    raise SupervisorError("scratch initdb did not exit successfully")
                self.initialization_stage = "verify_control"
                self._system_id, state = self._backend.control()
                if state != CONTROL_SHUTDOWN:
                    raise SupervisorError("scratch control file is not cleanly initialized")
                self._phase = "initialized"
            except Exception as exc:
                if self._init is None or self._init.poll() is not None:
                    self._backend.release()
                if isinstance(exc, SupervisorError):
                    raise
                raise SupervisorError("scratch initialization not confirmed; preserve all files") from None

    def _proof(self):
        child = self._child
        if child is None or child.poll() is not None:
            raise SupervisorError("owned scratch process is not running")
        pid, created, exe = self._backend.facts(child)
        system_id, _ = self._backend.control()
        if pid != child.pid or system_id != self._system_id:
            raise SupervisorError("owned scratch process identity changed")
        return DRIVER.ProcessProof(pid, created, exe, self.target.data_dir,
                                   self.target.host, self.target.port, system_id, self._approval.nonce, child)

    def start(self) -> None:
        with self._lock:
            if self._phase != "initialized":
                raise SupervisorError("scratch start requires this supervisor's fresh initialization")
            self._phase = "failed"
            try:
                if (not hmac.compare_digest(self._closure, DRIVER.closure_fingerprint())
                        or self._backend.control() != (self._system_id, CONTROL_SHUTDOWN)
                        or self._backend.listeners()):
                    raise SupervisorError("scratch prelaunch invariants changed")
                GATE.matrix_plan(DRIVER.ROOT)
                args = DRIVER.native_plan(self.target, self._approval, phase="start")
                self._child = self._backend.spawn("start", (*args, "-c", "logging_collector=off",
                    "-c", "log_min_error_statement=panic", "-c", "log_parameter_max_length=0",
                    "-c", "log_parameter_max_length_on_error=0"))
                # Retain the original native process object, not a reconstructed PID handle.
                self._started = self._proof()
                DRIVER.verify_process(self.target, self._approval, self._started, self._proof())
                deadline = self._backend.clock() + LISTEN_SECONDS
                while self._backend.clock() < deadline:
                    owners = self._backend.listeners()
                    if owners and owners != ((GATE.HOST, self._started.pid),):
                        raise SupervisorError("scratch listener ownership mismatch")
                    observed = self._proof()
                    DRIVER.verify_process(self.target, self._approval, self._started, observed)
                    if owners:
                        self._driver = DRIVER.StepDriver(self.target, self._approval, self._started,
                                                         approved_closure_sha256=self._closure)
                        self._phase = "listening"
                        return
                    self._backend.pause(0.1)
                raise SupervisorError("owned scratch listener did not become ready")
            except Exception as exc:
                if self._child is None:
                    self._backend.release()
                if isinstance(exc, SupervisorError):
                    raise
                raise SupervisorError("scratch start not confirmed; retain child proof and files") from None

    def step(self, conn) -> tuple[str, str]:
        """Caller must supply the genuine, separately bootstrapped guarded SQL transaction."""
        with self._lock:
            if self._phase != "listening" or self._driver is None:
                raise SupervisorError("scratch listener and migration driver not verified")
            self._phase = "failed"
            try:
                if self._backend.listeners() != ((GATE.HOST, self._started.pid),):
                    raise SupervisorError("scratch listener ownership mismatch")
                observed = self._proof()
                result = self._driver.step(conn, observed)
                self._phase = "listening"
                return result
            except Exception:
                raise SupervisorError("scratch driver failed; roll back and do not reuse this instance") from None

    def stop(self) -> None:
        """Fast, normally checkpointed PostgreSQL shutdown, never a forced kill."""
        with self._lock:
            if self._phase == "stopped":
                return
            if self._child is None or self._started is None:
                raise SupervisorError("no independently proved scratch server to stop")
            self._phase = "failed"
            try:
                if self._child.poll() is None:
                    observed = self._proof()
                    DRIVER.verify_process(self.target, self._approval, self._started, observed)
                    self._backend.signal_fast(self._child, (observed.pid, observed.created_ns, observed.executable))
                status = self._child.wait(timeout=STOP_SECONDS)
                if status != 0 or self._backend.control() != (self._system_id, CONTROL_SHUTDOWN):
                    raise SupervisorError("scratch clean shutdown not verified")
                self._backend.release()
                self._bootstrap_password = ""
                self._phase = "stopped"
            except Exception:
                raise SupervisorError("scratch shutdown not confirmed; preserve retained proof and files") from None



class _Windows:
    """Native adapter. Construct/react only after a separately approved live rehearsal."""

    def __init__(self):
        if os.name != "nt":
            raise SupervisorError("Windows native scratch capabilities unavailable")
        import ctypes
        from ctypes import wintypes

        # Preflight before allocating a directory or starting initdb.
        try:
            DRIVER.pinned_dbapi()  # Imports the exact local DBAPI only; never opens a connection.
        except Exception:
            raise SupervisorError("pinned scratch psycopg2 2.9.12 is unavailable") from None
        import win32api
        import win32con
        import win32file
        import win32pipe
        import win32process
        import win32security

        self._api, self._con, self._file = win32api, win32con, win32file
        self._pipe, self._process, self._sec = win32pipe, win32process, win32security
        self._ct, self._wintypes = ctypes, wintypes
        self._windows = Path(win32api.GetWindowsDirectory())
        self._system32 = Path(win32api.GetSystemDirectory())
        self._locks = ExitStack()
        self._target = self._approval = None
        self._owner = self._system_sid = None
        self._query_image = ctypes.WinDLL("kernel32", use_last_error=True).QueryFullProcessImageNameW
        self._query_image.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        self._query_image.restype = wintypes.BOOL
        self._query_tcp = ctypes.WinDLL("iphlpapi", use_last_error=True).GetExtendedTcpTable
        self._query_tcp.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
                                    wintypes.ULONG, ctypes.c_int, wintypes.ULONG]
        self._query_tcp.restype = wintypes.DWORD

    def _directory_acl(self, path: Path) -> None:
        # Restrict the directory to this Windows account plus system. Fail
        # closed on null/broad/conditional ACLs; privileged OS admins remain trusted.
        sec = self._sec
        sd = sec.GetNamedSecurityInfo(str(path), sec.SE_FILE_OBJECT,
                                      sec.OWNER_SECURITY_INFORMATION | sec.DACL_SECURITY_INFORMATION)
        dacl = sd.GetSecurityDescriptorDacl()
        protected = sd.GetSecurityDescriptorControl()[0] & 0x1000  # SE_DACL_PROTECTED
        if sd.GetSecurityDescriptorOwner() != self._owner or dacl is None or not protected:
            raise SupervisorError("scratch directory does not have the expected owner and DACL")
        owners = set()
        if not 1 <= dacl.GetAceCount() <= 2:
            raise SupervisorError("scratch directory ACL is not private")
        for index in range(dacl.GetAceCount()):
            ace_type, mask, sid = dacl.GetAce(index)
            if (ace_type[0] != 0 or sid not in (self._owner, self._system_sid)
                    or mask & 0x1F01FF != 0x1F01FF):
                raise SupervisorError("scratch directory ACL is not private")
            owners.add(sec.ConvertSidToStringSid(sid))
        if sec.ConvertSidToStringSid(self._owner) not in owners:
            raise SupervisorError("scratch directory owner access not verified")

    def _hold_dir(self, path: Path) -> None:
        GATE._safe_existing_dir(path)
        con, wf = self._con, self._file
        handle = wf.CreateFile(str(path), 0x80, con.FILE_SHARE_READ | con.FILE_SHARE_WRITE,
                               None, con.OPEN_EXISTING, 0x02000000 | 0x00200000, None)
        self._locks.callback(handle.Close)
        info = wf.GetFileInformationByHandle(handle)
        if not info[0] & 0x10 or info[0] & 0x400:
            raise SupervisorError("scratch directory handle is not an ordinary directory")
        self._directory_acl(path)

    def _pin_binaries(self) -> None:
        con, wf = self._con, self._file
        for name, expected in DRIVER.BIN_HASH.items():
            path = DRIVER._exe(name)
            handle = wf.CreateFile(str(path), con.GENERIC_READ, con.FILE_SHARE_READ,
                                   None, con.OPEN_EXISTING, 0x00200000, None)
            self._locks.callback(handle.Close)
            info = wf.GetFileInformationByHandle(handle)
            size = wf.GetFileSize(handle)
            if info[0] & 0x410 or info[7] != 1 or not 0 < size <= 64 * 1024 * 1024:
                raise SupervisorError("scratch executable cannot be pinned")
            digest = sha256()
            consumed = 0
            while consumed < size:
                status, block = wf.ReadFile(handle, min(size - consumed, 1024 * 1024))
                if status or not block:
                    raise SupervisorError("scratch executable read incomplete")
                digest.update(block)
                consumed += len(block)
            if not hmac.compare_digest(digest.hexdigest(), expected):
                raise SupervisorError("scratch executable bytes changed while locking")

    def prepare(self, target, approval) -> None:
        _require_shape(target, approval)
        self._target, self._approval = target, approval
        sec = self._sec
        token = sec.OpenProcessToken(self._api.GetCurrentProcess(), self._con.TOKEN_QUERY)
        try:
            self._owner = sec.GetTokenInformation(token, sec.TokenUser)[0]
            if sec.GetTokenInformation(token, sec.TokenElevation):
                raise SupervisorError("scratch process must not use an elevated Windows token")
        finally:
            token.Close()
        self._system_sid = sec.CreateWellKnownSid(sec.WinLocalSystemSid, None)
        if self._owner == self._system_sid:
            raise SupervisorError("scratch must run under the dedicated interactive owner, not SYSTEM")
        self._hold_dir(GATE.SCRATCH_BASE)
        self._pin_binaries()
        if self.listeners():
            raise SupervisorError("scratch port already in use")
        sid_text = sec.ConvertSidToStringSid(self._owner)
        descriptor = sec.ConvertStringSecurityDescriptorToSecurityDescriptor(
            "O:" + sid_text + "D:P(A;OICI;FA;;;" + sid_text + ")(A;OICI;FA;;;SY)", 1
        )
        attributes = sec.SECURITY_ATTRIBUTES()
        attributes.SECURITY_DESCRIPTOR = descriptor
        attributes.bInheritHandle = False
        for path in (target.data_dir.parent, target.data_dir, target.data_dir.parent / "tmp"):
            self._file.CreateDirectory(str(path), attributes)  # ERROR_ALREADY_EXISTS is fatal.
            self._hold_dir(path)
        GATE.validate_target(target, approval)

    @staticmethod
    def require_initialization_containment() -> None:
        # No race-free owned process group is implemented yet. Do not launch
        # initdb without one: its native descendants can outlive a timeout.
        raise SupervisorError("native initialization process containment unavailable")

    def spawn(self, phase: str, args: tuple):
        if phase == "init":
            self.require_initialization_containment()
        if self._target is None or not isinstance(args, tuple):
            raise SupervisorError("scratch child launch unprepared")
        expected = DRIVER.native_plan(self._target, self._approval, phase=phase)
        extra = (("--no-clean", "--no-instructions") if phase == "init" else
                 ("-c", "logging_collector=off", "-c", "log_min_error_statement=panic",
                  "-c", "log_parameter_max_length=0", "-c", "log_parameter_max_length_on_error=0"))
        if args != (*expected, *extra):
            raise SupervisorError("scratch executable arguments differ from pinned plan")
        scratch_tmp = self._target.data_dir.parent / "tmp"
        env = {"SystemRoot": str(self._windows), "WINDIR": str(self._windows),
               "COMSPEC": str(self._system32 / "cmd.exe"), "PATH": str(self._system32),
               "TEMP": str(scratch_tmp), "TMP": str(scratch_tmp)}
        return subprocess.Popen(
            tuple(map(str, args)), executable=str(expected[0]), shell=False,
            cwd=self._target.data_dir.parent, env=env, close_fds=True,
            creationflags=subprocess.CREATE_NO_WINDOW,  # No CONIN$; only the private input pipe.
            stdin=subprocess.PIPE if phase == "init" else subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

    @staticmethod
    def initialize(child, stdin: bytes, timeout: int) -> int:
        child.communicate(input=stdin, timeout=timeout)
        return child.returncode

    def facts(self, child) -> tuple[int, int, Path]:
        from calendar import timegm

        handle = int(child._handle)  # Windows Popen owns and retains this native HANDLE.
        process = self._process
        pid = process.GetProcessId(handle)
        created = process.GetProcessTimes(handle)["CreationTime"]
        path = self._ct.create_unicode_buffer(32768)
        length = self._wintypes.DWORD(len(path))
        if not self._query_image(handle, 0, path, self._ct.byref(length)):
            raise SupervisorError("retained process image unavailable")
        created_ns = timegm(created.utctimetuple()) * 1_000_000_000 + created.microsecond * 1000
        return pid, created_ns, Path(path.value)

    def listeners(self) -> tuple[tuple[str, int], ...]:
        import socket

        ct, w = self._ct, self._wintypes
        length = w.DWORD()
        if self._query_tcp(None, ct.byref(length), False, 2, 3, 0) != 122:
            raise SupervisorError("Windows TCP ownership table unavailable")
        # AF_INET, TCP_TABLE_OWNER_PID_LISTENER. No socket connect or packet.
        for _ in range(4):
            if not 4 <= length.value <= 16 * 1024 * 1024:
                break
            table = ct.create_string_buffer(length.value)
            rc = self._query_tcp(table, ct.byref(length), False, 2, 3, 0)
            if rc == 122:
                continue
            if rc != 0:
                break
            rows, = struct.unpack_from("<I", table)
            if rows > (length.value - 4) // 24:
                break
            out = []
            for i in range(rows):
                _, ip, port, _, _, pid = struct.unpack_from("<6I", table, 4 + 24 * i)
                if socket.ntohs(port & 0xFFFF) == GATE.PORT:
                    out.append((socket.inet_ntoa(struct.pack("<I", ip)), pid))
            return tuple(sorted(out))
        raise SupervisorError("Windows TCP ownership table did not stabilize")

    def signal_fast(self, child, expected: tuple[int, int, Path]) -> None:
        # Connect only to the PostgreSQL signal IPC owned by our retained child,
        # never to a PostgreSQL data connection or to a PID reopened via pg_ctl.
        if child.poll() is not None or self.facts(child) != expected:
            raise SupervisorError("scratch signal recipient is not still owned")
        wf, con, p = self._file, self._con, self._pipe
        pipe = wf.CreateFile(r"\\.\pipe\pgsignal_" + str(expected[0]),
                             con.GENERIC_READ | con.GENERIC_WRITE, 0, None,
                             con.OPEN_EXISTING, 0x00110000, None)  # SQOS identification only.
        try:
            if (p.GetNamedPipeServerProcessId(pipe) != expected[0]
                    or child.poll() is not None or self.facts(child) != expected):
                raise SupervisorError("scratch signal pipe owner mismatch")
            p.SetNamedPipeHandleState(pipe, p.PIPE_READMODE_MESSAGE | p.PIPE_NOWAIT, None, None)
            # Never fall back to a blocking write or a broad console signal.
            status, written = wf.WriteFile(pipe, b"\x02")
            if status or written != 1:
                raise SupervisorError("owned scratch shutdown signal not accepted")
            deadline = self.clock() + 1.0
            while self.clock() < deadline:
                if child.poll() is not None:
                    return  # The caller still verifies clean exit plus pg_control state.
                _, available, _ = p.PeekNamedPipe(pipe, 0)
                if available:
                    read_status, receipt = wf.ReadFile(pipe, 1)
                    if read_status or receipt != b"\x02":
                        raise SupervisorError("scratch shutdown acknowledgment mismatch")
                    return
                self.pause(0.01)
            raise SupervisorError("scratch shutdown acknowledgment timed out")
        finally:
            pipe.Close()

    def control(self) -> tuple[str, int]:
        return _cold_control(self._target)

    def release(self) -> None:
        self._locks.close()

    clock = staticmethod(time.monotonic)
    pause = staticmethod(time.sleep)


