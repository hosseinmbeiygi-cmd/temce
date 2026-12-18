"""Local Windows control for the shared, append-only TSETMC intraday worker."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from core.config import settings

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "artifacts" / "tsetmc_intraday_backfill_1000_20261206"
SCRIPT = ROOT / "scripts" / "backfill_tsetmc_intraday_gaps.py"
FLOOR = 18 * 1024**3
START_GRACE = 30
TAIL_BYTES = 64 * 1024
LOG_NAME = re.compile(r"market_priority(?:_resume(?:[1-9][0-9]*|_[0-9]{8}_[0-9]{6})|_app_[a-f0-9]{32})?\.stdout\.jsonl")
PROVIDER_HTTP = re.compile(r"Provider returned HTTP (401|403|429)\b")


class BackfillUnavailable(Exception):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


def _same_local_db() -> bool:
    try:
        line = next(line for line in (ROOT / ".env").read_text(encoding="utf-8-sig").splitlines()
                    if line.startswith("DATABASE_URL="))
        worker = urlsplit(line.split("=", 1)[1].strip().strip('"').strip("'"))
        api = urlsplit(settings.database_url)
        return (
            api.scheme.split("+")[0] == worker.scheme.split("+")[0] == "postgresql"
            and api.hostname in {"localhost", "127.0.0.1", "::1"}
            and worker.hostname == api.hostname
            and (worker.port or 5432) == (api.port or 5432)
            and worker.path == api.path == "/my_first_db"
        )
    except (OSError, StopIteration, ValueError):
        return False


def _available() -> bool:
    return (
        os.name == "nt"
        and settings.enable_local_tsetmc_backfill
        and _same_local_db()
        and SCRIPT.is_file()
        and importlib.util.find_spec("psycopg2") is not None
        and importlib.util.find_spec("jdatetime") is not None
    )


@contextmanager
def _lock(path: Path, *, create: bool = False):
    import msvcrt

    try:
        handle = path.open("a+b" if create else "r+b")
    except FileNotFoundError:
        yield True
        return
    with handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as e:
            if e.errno not in (13, 36):
                raise
            yield False
        else:
            try:
                yield True
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def _log_events(path: Path) -> list[dict]:
    with path.open("rb") as f:
        size = f.seek(0, os.SEEK_END)
        start = max(0, size - TAIL_BYTES)
        f.seek(start)
        lines = f.read(TAIL_BYTES).splitlines()
    events = []
    for line in lines[1 if start else 0:]:
        try:
            event = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def _latest_log() -> Path | None:
    files = (
        p for p in OUT.glob("market_priority*.stdout.jsonl")
        if LOG_NAME.fullmatch(p.name) and p.is_file() and not p.is_symlink()
    )
    return max(files, key=lambda p: p.stat().st_mtime_ns, default=None)


def _latest_result(path: Path | None, locked: bool, free: int) -> dict:
    events = _log_events(path) if path else []
    latest = events[-1] if events else {}
    event = latest.get("event")
    stop_reason = latest.get("reason", "") if event == "stopped" else ""
    provider = PROVIDER_HTTP.search(stop_reason) if isinstance(stop_reason, str) else None
    capacity_stop = False
    if stop_reason == "stopped after repeated failures":
        for item in reversed(events[:-1]):
            kind = item.get("event")
            if kind in {"start", "inserted", "present"}:
                break
            if (kind == "db_write_failed" and item.get("pg_sqlstate") == "53400") or (
                kind == "job_failed" and item.get("reason") == "ConfigurationLimitExceeded"
            ):
                capacity_stop = True
                break
    last_insert = next((e for e in reversed(events) if e.get("event") == "inserted"), None)
    queue = next((e for e in reversed(events) if e.get("event") == "queued"), None)
    if locked:
        state = "running"
    elif provider:
        state = "provider_blocked"
    elif capacity_stop:
        state = "database_blocked"
    elif free < FLOOR:
        state = "disk_reserve"
    elif event == "end":
        totals, scans = latest.get("totals", []), latest.get("day_scans", [])
        unfinished = (latest.get("ambiguous_symbol_sessions")
                      or not scans or sum(n for s, n in scans if s == "ok") != 1000
                      or any(s != "ok" for s, *_ in scans)
                      or any(s in {"failed", "queued"} for s, *_ in totals))
        state = "incomplete" if unfinished else "complete"
    elif path and not events and "_app_" in path.name and time.time() - path.stat().st_mtime < START_GRACE:
        state = "starting"
    else:
        state = "interrupted" if path else "ready"
    return {
        "enabled": True, "state": state, "source": "TSETMC",
        "anchor": "2026-12-06", "sessions": 1000, "priority_symbols": 50,
        "free_bytes": free, "reserve_bytes": FLOOR,
        "last_event_utc": latest.get("utc"),
        "provider_http": int(provider[1]) if provider else None,
        "queue_at_start": queue.get("jobs") if queue else None,
        "last_insert": {k: last_insert.get(k) for k in ("symbol", "day", "rows")} if last_insert else None,
    }


def status() -> dict:
    if not _available():
        return {"enabled": False, "state": "disabled", "source": "TSETMC"}
    with _lock(OUT / "run.lock") as unlocked:
        locked = not unlocked
    return _latest_result(_latest_log(), locked, shutil.disk_usage(ROOT).free)


def start() -> dict:
    if not _available():
        raise BackfillUnavailable("disabled")
    OUT.mkdir(parents=True, exist_ok=True)
    with _lock(OUT / "app-launch.lock", create=True) as first:
        if not first:
            raise BackfillUnavailable("starting")
        current = status()
        state = current["state"]
        if state in {"running", "starting", "provider_blocked", "database_blocked", "disk_reserve", "complete"}:
            raise BackfillUnavailable(state)
        stem = OUT / f"market_priority_app_{uuid4().hex}"
        with stem.with_suffix(".stdout.jsonl").open("xb") as stdout, stem.with_suffix(".stderr.log").open("xb") as stderr:
            subprocess.Popen(
                [sys.executable, "-B", "-u", str(SCRIPT), "run-all"], cwd=ROOT,
                stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
            )
        return {**current, "state": "starting"}
