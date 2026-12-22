"""No network or database: five-symbol filter and CLI fail-closed tests."""
import sys
from importlib import import_module
from pathlib import Path

import pytest


@pytest.fixture
def script(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    return import_module("backfill_official_daily_gaps_20261208")


def test_focused_scope_never_includes_unrequested_rows(script):
    rows = [(1, "11"), (2, "22"), (3, "33")]
    assert script.select_requested(rows, ["33", "11"]) == [(1, "11"), (3, "33")]
    assert script.select_requested(rows, []) == rows


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX-specific flock assertion")
def test_posix_file_lock_is_nonblocking_and_exclusive(script, tmp_path):
    lock_path = tmp_path / "lock"
    with lock_path.open("a+b") as first, lock_path.open("a+b") as second:
        script._lock_nonblocking(first)
        with pytest.raises(BlockingIOError):
            script._lock_nonblocking(second)


def test_unverified_id_does_not_fall_back_to_market(script):
    with pytest.raises(RuntimeError, match="requested_instrument_not_exactly_eligible"):
        script.select_requested([(1, "11"), (2, "22")], ["11", "33"])


@pytest.mark.parametrize("ids", [["0"], ["11", "11"], ["11", "22", "33", "44", "55", "66"]])
def test_cli_rejects_invalid_duplicate_or_large_scope_before_touching_out(script, monkeypatch, tmp_path, ids):
    dest = tmp_path / "not-created"
    monkeypatch.setattr(script, "OUT", dest)
    argv = ["daily", "--enable-download"]
    for code in ids:
        argv.extend(("--only-ins-code", code))
    monkeypatch.setattr("sys.argv", argv)
    with pytest.raises(SystemExit) as err:
        script.main()
    assert err.value.code == 2 and not dest.exists()
