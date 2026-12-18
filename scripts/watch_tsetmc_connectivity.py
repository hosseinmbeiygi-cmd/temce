"""Finite, direct TSETMC health watch; resume the existing downloader exactly once."""
import json
import msvcrt
import os
import shutil
import ssl
import subprocess
import sys
import time
from datetime import UTC, date, datetime
from urllib import error, request

import backfill_tsetmc_intraday_gaps as ticks

SECONDS = 300
ATTEMPTS = 144
SAMPLE_ID = "13776158524422303"
SAMPLE_DAY = date(2026, 9, 22)
CONTROL_COUNT, CONTROL_VOLUME = 10, 2034
WALL_SECONDS = SECONDS * ATTEMPTS


def acquire(handle):
    handle.seek(0)
    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)


def worker_busy():
    with (ticks.OUT / "run.lock").open("a+b") as lock:
        try:
            acquire(lock)
        except OSError:
            return True
    return False


def sample():
    opener = request.build_opener(request.ProxyHandler({}), ticks.NoRedirect())
    url = ticks.BASE + f"Trade/GetTradeHistory/{SAMPLE_ID}/{SAMPLE_DAY:%Y%m%d}/false"
    with opener.open(request.Request(url, headers=ticks.HEADERS), timeout=8) as reply:
        if reply.status != 200 or reply.headers.get_content_type() != "application/json":
            raise ticks.StopRun("unexpected content type or status")
        body = reply.read(1024 * 1024 + 1)
    if len(body) > 1024 * 1024:
        raise ticks.StopRun("unexpected size")
    ticks.prepare_ticks(body, SAMPLE_ID, SAMPLE_DAY, CONTROL_COUNT, CONTROL_VOLUME)


def launch():
    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    tag = "market_priority_resume_" + stamp
    root = ticks.OUT / tag
    with root.with_suffix(".stdout.jsonl").open("xb") as log, root.with_suffix(".stderr.log").open("xb") as err:
        proc = subprocess.Popen(
            [sys.executable, "-u", "-B", "scripts/backfill_tsetmc_intraday_gaps.py", "run-all"],
            cwd=ticks.ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=err,
            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    with root.with_suffix(".pid").open("x", encoding="ascii") as p:
        print(proc.pid, file=p)
    ticks.note("launch_requested", tag=tag, pid=proc.pid)
    for _ in range(25):
        try:
            with root.with_suffix(".stdout.jsonl").open(encoding="utf-8") as stream:
                started = any(json.loads(x).get("event") == "start" for x in stream if x.strip())
        except (ValueError, OSError):
            started = False
        if started and proc.poll() is None:
            ticks.note("resumed", tag=tag,pid=proc.pid)
            return 0
        if proc.poll() is not None:
            ticks.note("stopped", reason="downloader exited before verified startup", code=proc.returncode)
            return 2
        time.sleep(0.4)
    ticks.note("stopped", reason="downloader startup not yet verified", tag=tag,pid=proc.pid)
    return 2


def main():
    if not (ticks.OUT / "state.sqlite").is_file():
        raise ticks.StopRun("existing ledger missing; no new queue")
    with (ticks.OUT / "connectivity_watch.lock").open("a+b") as lock:
        acquire(lock)
        ticks.note("watch_started", pid=os.getpid(), interval_seconds=SECONDS, max_attempts=ATTEMPTS)
        until = time.monotonic() + WALL_SECONDS
        for n in range(1, ATTEMPTS + 1):
            if time.monotonic() >= until:
                break
            if worker_busy():
                ticks.note("stopped", reason="another downloader or recovery is active")
                return 2
            if shutil.disk_usage(ticks.ROOT).free <= ticks.FLOOR:
                ticks.note("stopped", reason="disk reserve threshold")
                return 2
            tick = time.monotonic()
            try:
                sample()
            except error.HTTPError as exc:
                if exc.code in (401, 403, 429):
                    ticks.note("stopped", reason="official access or rate restriction", status=exc.code,
                               retry_after=(exc.headers.get("Retry-After") or "")[:80])
                    return 2
                ticks.note("unavailable", attempt=n, status=exc.code)
            except error.URLError as exc:
                if isinstance(exc.reason, ssl.SSLError):
                    ticks.note("stopped", reason="invalid TLS certificate or protocol")
                    return 2
                ticks.note("unavailable", attempt=n, kind=type(exc.reason).__name__)
            except TimeoutError:
                ticks.note("unavailable", attempt=n, kind="TimeoutError")
            except (ticks.StopRun, ValueError, KeyError, TypeError) as exc:
                ticks.note("stopped", reason="official response unverified", kind=type(exc).__name__)
                return 2
            else:
                if worker_busy() or shutil.disk_usage(ticks.ROOT).free <= ticks.FLOOR:
                    ticks.note("stopped", reason="worker or disk guard after validation")
                    return 2
                ticks.note("official_response_verified", count=CONTROL_COUNT, volume=CONTROL_VOLUME)
                return launch()
            if n < ATTEMPTS:
                time.sleep(max(0, min(tick + SECONDS, until) - time.monotonic()))
        ticks.note("expired", reason="bounded connectivity watch finished without successful resume")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

