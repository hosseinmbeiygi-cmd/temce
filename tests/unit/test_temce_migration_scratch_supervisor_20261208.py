"""No real process, socket, pipe, PostgreSQL or secrets in supervisor tests."""
from __future__ import annotations

import runpy
import struct
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

MOD = SimpleNamespace(**runpy.run_path(str(
    Path(__file__).resolve().parents[2] / "scripts" / "temce_migration_scratch_supervisor_20261208.py"
)))
PW = "x" * 43
NONCE = "a" * 64
CLOSURE = "c" * 64
PID = 91234
EXE = Path("fixture-postgres.exe")


class Child:
    def __init__(self, identity: int):
        self.pid = identity
        self.status = None

    def poll(self):
        return self.status

    def wait(self, *, timeout):
        assert timeout == MOD.STOP_SECONDS
        if self.status is None:
            raise subprocess.TimeoutExpired("fixture-do-not-log", timeout)
        return self.status


class Backend:
    def __init__(self):
        self._time = 0.0
        self.started = None
        self.target = None
        self.wait_for_listener = True
        self.created = 1544511640000
        self.id_at_start = "123"
        self.state = MOD.CONTROL_SHUTDOWN
        self.events = []
        self.override_listeners = None
        self.init_error = None

    def prepare(self, target, _approval):
        self.target = target
        target.data_dir.mkdir(parents=True)
        self.events.append("prepare")

    def spawn(self, phase, args):
        assert PW not in repr(args) and NONCE not in repr(args)
        self.events.append(("spawn", phase))
        if phase == "init":
            assert "--pwprompt" in args and "--no-clean" in args and "--auth-host=scram-sha-256" in args
            assert "--pwfile" not in args
            return Child(PID - 1)
        assert args[0] == EXE
        assert "-h" in args and args[args.index("-h") + 1] == "127.0.0.1"
        assert "-p" in args and args[args.index("-p") + 1] == "55873"
        self.started = Child(PID)
        self.state = 6
        return self.started

    def initialize(self, child, stdin, timeout):
        parts = stdin.split(b"\n")
        assert len(parts) == 3 and parts[0] == parts[1] and not parts[2]
        assert len(parts[0]) == 43 and parts[0] != PW.encode("ascii")
        assert timeout == MOD.INIT_SECONDS
        if self.init_error:
            raise self.init_error
        (self.target.data_dir / "PG_VERSION").write_bytes(b"18\n")
        child.status = 0
        return 0

    def facts(self, child):
        assert child is self.started
        return child.pid, self.created, EXE

    def control(self):
        return self.id_at_start, self.state

    def listeners(self):
        if self.override_listeners is not None:
            return self.override_listeners
        if self.started and self.wait_for_listener:
            return ((MOD.GATE.HOST, self.started.pid),)
        return ()

    def signal_fast(self, child, facts):
        assert child is self.started and (PID, self.created, EXE) == facts
        self.events.append("signal")
        self.state = MOD.CONTROL_SHUTDOWN
        child.status = 0

    def release(self):
        self.events.append("release")

    def clock(self):
        return self._time

    def pause(self, delay):
        self._time += delay


@pytest.fixture
def plan(monkeypatch, tmp_path):
    base = tmp_path / "scratch"
    instance = "1234567890abcdef"
    g = MOD.GATE
    monkeypatch.setattr(g, "SCRATCH_BASE", base)
    monkeypatch.setitem(g.validate_target.__kwdefaults__, "scratch_base", base)
    monkeypatch.setitem(MOD.DRIVER.native_plan.__globals__, "_exe",
                        lambda name: EXE if name == "postgres.exe" else Path("fixture-initdb.exe"))
    monkeypatch.setattr(MOD.DRIVER, "closure_fingerprint", lambda: CLOSURE)
    approval = g.Approval(instance, "fresh", NONCE, PW)
    target = g.Target(g.HOST, g.PORT, base / instance / "pgdata",
                      "temce_scratch_" + instance, "scratch_" + instance, NONCE)
    return target, approval


def _supervisor(plan, backend=None):
    return MOD.Supervisor(*plan, approved_closure_sha256=CLOSURE,
                          runtime_cleared=True, _backend=backend or Backend())


def test_exact_endpoints_and_authorization_before_any_action(plan):
    from dataclasses import replace

    target, approval = plan
    b = Backend()
    with pytest.raises(MOD.SupervisorError, match="runtime clearance"):
        MOD.Supervisor(target, approval, approved_closure_sha256=CLOSURE, _backend=b)
    for wrong in (
        replace(target, port=5432), replace(target, port=55461),
        replace(target, host="localhost"), replace(target, host="0.0.0.0"),
        replace(target, data_dir=Path("G:/TEMCE_Restore_Rehearsal_20261208_run3")),
        replace(target, role="postgres"), replace(target, nonce="غيرمجاز"),
    ):
        with pytest.raises(MOD.SupervisorError, match="invalid dedicated scratch target"):
            _supervisor((wrong, approval), b)
    assert not b.events


def test_fresh_init_launch_and_clean_stop_check_actual_proof(plan):
    b = Backend()
    s = _supervisor(plan, b)
    with pytest.raises(MOD.SupervisorError, match="fresh initialization"):
        s.start()
    s.initialize()
    s.start()
    assert s._started.retained_handle is b.started
    assert s._started.created_ns == b.created
    assert plan[0].data_dir.is_dir()
    assert s._started.system_identifier == "123"
    s.stop()
    s.stop()
    assert b.events == ["prepare", ("spawn", "init"), ("spawn", "start"), "signal", "release"]
    assert plan[0].data_dir.is_dir()


def test_same_retained_process_passed_to_real_guarded_driver(plan, monkeypatch):
    b = Backend()
    s = _supervisor(plan, b)
    s.initialize()
    s.start()
    assert isinstance(s._driver, MOD.DRIVER.StepDriver)
    # Driver is genuine: a plain object is not a real attested SQL transaction.
    with pytest.raises(MOD.SupervisorError, match="roll back"):
        s.step(object())
    with pytest.raises(MOD.SupervisorError, match="not verified"):
        s.step(object())
    s.stop()


def test_dispatch_passes_same_connection_and_fresh_os_proof(plan, monkeypatch):
    b = Backend()
    s = _supervisor(plan, b)
    driver = Mock()
    driver.step.return_value = ("upgrade", MOD.GATE.HEAD)
    make_driver = Mock(return_value=driver)
    monkeypatch.setattr(MOD.DRIVER, "StepDriver", make_driver)
    conn = object()
    s.initialize()
    s.start()
    assert s.step(conn) == ("upgrade", MOD.GATE.HEAD)
    supplied, observed = driver.step.call_args.args
    assert supplied is conn
    assert observed.retained_handle is b.started
    assert make_driver.call_args.kwargs["approved_closure_sha256"] == CLOSURE
    b.override_listeners = ((MOD.GATE.HOST, PID + 1),)
    with pytest.raises(MOD.SupervisorError, match="roll back"):
        s.step(conn)
    assert driver.step.call_count == 1
    s.stop()


def test_listener_timeout_retains_only_owned_handle_and_can_stop(plan):
    b = Backend()
    b.wait_for_listener = False
    s = _supervisor(plan, b)
    s.initialize()
    with pytest.raises(MOD.SupervisorError, match="did not become ready"):
        s.start()
    assert b._time >= MOD.LISTEN_SECONDS
    assert "release" not in b.events
    s.stop()
    assert b.events[-2:] == ["signal", "release"]


def test_pid_reuse_or_cluster_change_blocks_shutdown_without_signal(plan):
    b = Backend()
    s = _supervisor(plan, b)
    s.initialize()
    s.start()
    b.created += 1
    with pytest.raises(MOD.SupervisorError, match="shutdown not confirmed"):
        s.stop()
    assert "signal" not in b.events and "release" not in b.events
    b.id_at_start = "456"
    with pytest.raises(MOD.SupervisorError, match="shutdown not confirmed"):
        s.stop()
    assert "signal" not in b.events


def test_init_failure_is_sealed_and_sensitive_exception_not_reported(plan):
    b = Backend()
    b.init_error = RuntimeError("do not expose " + PW)
    s = _supervisor(plan, b)
    with pytest.raises(MOD.SupervisorError, match="initialization not confirmed") as exc:
        s.initialize()
    assert PW not in str(exc.value) and exc.value.__cause__ is None
    assert "release" not in b.events  # Retain protections if an init child may still be alive.
    with pytest.raises(MOD.SupervisorError, match="single-use"):
        s.initialize()
    with pytest.raises(MOD.SupervisorError, match="fresh initialization"):
        s.start()


def test_preflight_busy_does_not_launch_child(plan):
    b = Backend()
    b.override_listeners = ((MOD.GATE.HOST, PID + 1),)
    s = _supervisor(plan, b)
    with pytest.raises(MOD.SupervisorError, match="already in use"):
        s.initialize()
    assert b.events == ["prepare", "release"]


def test_control_version_and_identity_header_is_defensive():
    header = struct.pack("<QIII", 123, MOD.CONTROL_VERSION, 202506291, 1)
    raw = header.ljust(MOD.CONTROL_BYTES, b"\0")
    assert MOD._control_fields(raw) == ("123", 1)
    for wrong in (raw[:-1], b"\0" * len(raw), raw[:8] + b"\x00" * 4 + raw[12:]):
        with pytest.raises(MOD.SupervisorError):
            MOD._control_fields(wrong)


@pytest.mark.parametrize("pipe_owner,live_after_open,allowed", [
    (PID + 1, True, False), (PID, False, False), (PID, True, True),
])
def test_signal_pipe_owner_checked_against_retained_handle(pipe_owner, live_after_open, allowed):
    adapter = object.__new__(MOD._Windows)
    child = Child(PID)
    facts = (PID, 123, EXE)
    pipe = Mock()

    def open_pipe(*_args):
        if not live_after_open:
            child.status = 1
        return pipe

    adapter.facts = Mock(return_value=facts)
    adapter._file = SimpleNamespace(CreateFile=open_pipe, WriteFile=Mock(return_value=(0, 1)),
                                    ReadFile=Mock(return_value=(0, b"\x02")))
    adapter._pipe = SimpleNamespace(GetNamedPipeServerProcessId=lambda _pipe: pipe_owner,
                                    SetNamedPipeHandleState=Mock(), PeekNamedPipe=Mock(return_value=(b"", 1, 1)),
                                    PIPE_READMODE_MESSAGE=2, PIPE_NOWAIT=1)
    adapter._con = SimpleNamespace(GENERIC_READ=1, GENERIC_WRITE=2, OPEN_EXISTING=3)
    if allowed:
        adapter.signal_fast(child, facts)
        adapter._file.WriteFile.assert_called_once_with(pipe, b"\x02")
    else:
        with pytest.raises(MOD.SupervisorError, match="owner mismatch"):
            adapter.signal_fast(child, facts)
        adapter._file.WriteFile.assert_not_called()
    pipe.Close.assert_called_once()



def test_native_spawn_accepts_only_exact_plan_and_private_stdio(plan, monkeypatch):
    target, approval = plan
    target.data_dir.mkdir(parents=True)
    adapter = object.__new__(MOD._Windows)
    adapter._target, adapter._approval = target, approval
    adapter._windows = Path("fixture-windows")
    adapter._system32 = Path("fixture-system32")
    launch = Mock(return_value=object())
    monkeypatch.setattr(subprocess, "Popen", launch)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    base = MOD.DRIVER.native_plan(target, approval, phase="init")
    with pytest.raises(MOD.SupervisorError, match="containment unavailable"):
        adapter.spawn("init", (*base, "--no-clean", "--no-instructions"))
    launch.assert_not_called()
    # Exercise pinned arguments and stdio only through the mocked launch below.
    monkeypatch.setattr(adapter, "require_initialization_containment", Mock())
    with pytest.raises(MOD.SupervisorError, match="arguments differ"):
        adapter.spawn("init", (*base, "--no-clean", "--no-instructions", "--pwfile=fixture"))
    launch.assert_not_called()
    adapter.spawn("init", (*base, "--no-clean", "--no-instructions"))
    args, kwargs = launch.call_args
    assert PW not in repr(args) + repr(kwargs) and NONCE not in repr(args) + repr(kwargs)
    assert kwargs["stdin"] == subprocess.PIPE and kwargs["stdout"] == subprocess.DEVNULL
    assert kwargs["stderr"] == subprocess.DEVNULL and kwargs["shell"] is False
    assert kwargs["close_fds"] is True and kwargs["creationflags"] == subprocess.CREATE_NO_WINDOW
    assert set(kwargs["env"]) == {"SystemRoot", "WINDIR", "COMSPEC", "PATH", "TEMP", "TMP"}

