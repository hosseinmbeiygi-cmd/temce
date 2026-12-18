"""TEMCE finite recovery loop for the three approved public download queues.

No provider credentials, proxy settings, destructive operations, or live app actions.
Only modules already used for public ingestion may write their usual approved queues.
"""
from __future__ import annotations

import argparse
import json
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ART = ROOT / "artifacts"
FLOOR = 18 * 1024**3
DAILY = ART / "tsetmc_daily_gap_backfill_20261208"
TICKS = ART / "tsetmc_intraday_backfill_1000_20261206"
CODAL = ART / "codal_public_archive"
CONTROL = ART / "temce_public_download_supervisor_20261208"
PERIOD = 300
SCRIPTS = {
    "daily": ("backfill_official_daily_gaps_20261208.py",),
    "intraday": ("backfill_tsetmc_intraday_gaps.py", "watch_tsetmc_connectivity.py"),
    "codal": ("backfill_codal_public_archive.py",),
}


def ts():
    return datetime.now(UTC).timestamp()


def crossing(value):
    return datetime.fromisoformat(value).timestamp()


def emit(kind, **values):
    print(json.dumps({"utc": datetime.now(UTC).isoformat(), "event": kind, **values}), flush=True)


def active(scripts):
    import psutil

    for p in psutil.process_iter(("name", "cmdline")):
        cmd = p.info.get("cmdline") or ()
        if (p.info.get("name") or "").lower().startswith("python") and any(
            item.replace("\\", "/").rsplit("/", 1)[-1].lower() in scripts for item in cmd
        ):
            return True
    return False


def meta(path, table):
    if table not in {"control", "crawl_control"} or not path.is_file():
        raise RuntimeError("missing queue or invalid metadata table")
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2) as db:
        return dict(db.execute(f"SELECT key,value FROM {table} WHERE key IN ('manual_review','retry_not_before','pause_until')"))


def events(path, limit=1000):
    if path is None:
        return []
    with path.open("rb") as inp:
        if inp.seek(0, 2) > 384 * 1024:
            inp.seek(-384 * 1024, 2)
            inp.readline()
        else:
            inp.seek(0)
        entries=[]
        for raw in inp.readlines()[-limit:]:
            try:
                event=json.loads(raw)
                if isinstance(event, dict):
                    entries.append(event)
            except (ValueError, UnicodeError):
                continue
    return entries


def newest(folder, pattern):
    return max(folder.glob(pattern), default=None, key=lambda p: p.name)


def current_terminal(path, accepted):
    rows=events(path)
    return rows, next((e for e in reversed(rows) if e.get("event") in accepted), None)


def restricted(event):
    reason=str(event.get("reason", "")).lower()
    return event.get("status") in (401,403,429) or any(
        x in reason for x in ("http 401","http 403","http 429","challenge","unexpected redirect",
                              "unverified response","certificate","sslerror","disk reserve","disk_floor",
                              "manual review","requires_review","provider returned html")
    )


def daily_decision(rows, result, now, n):
    if not result:
        return "no_terminal"
    if restricted(result):
        return "restricted"
    counts=result.get("counts") or {}
    age=now-crossing(result["utc"])
    if result["event"]=="finished_batch":
        if not counts.get("official_days_valid"):
            return "no_verified_progress"
        if sum(r.get("reason")=="QueryCanceled" for r in rows)>=2 and age<1800:
            return "db_cooldown"
        if n is None or n<=0:
            return "queue_completion_check"
        return "resume" if age>=900 else "batch_spacing"
    reason=result.get("reason")
    if reason in {"official_http_error","transport_or_unverified_response"}:
        transient=result.get("status",0)>=500 or result.get("kind") in {"TimeoutError","URLError","ConnectionResetError"}
        if transient:
            return "wait_transient" if age<1800 else "resume_once"
    return "manual_check"


def intraday_decision(rows,result,now):
    if not result:
        return "no_terminal"
    if restricted(result):
        return "restricted"
    raw=result.get("utc","")
    if not raw:
        return "manual_check"
    at=datetime.fromisoformat(raw)
    if at.tzinfo is None:
        at=at.replace(tzinfo=UTC)
    if result["event"]=="end":
        return "end_with_gaps" if result.get("unverified_days") or result.get("ambiguous_symbol_sessions") or any(
            x[0] in {"queued","failed"} and x[1] for x in result.get("totals",[])
        ) else "complete"
    reason=result.get("reason","")
    if "HTTPS unavailable before HTTP response" in reason or reason=="stopped after repeated failures":
        if now-at.timestamp()<900:
            return "wait_transient"
        return "resume_once"
    return "manual_check"


def spawn(folder, tag, script, args):
    prefix=folder/(tag+datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"))
    with prefix.with_suffix(".stdout.jsonl").open("xb") as out, prefix.with_suffix(".stderr.log").open("xb") as err:
        proc=subprocess.Popen([sys.executable,"-X","utf8","-u","-B",str(ROOT/"scripts"/script),*args],
            cwd=ROOT,stdin=subprocess.DEVNULL,stdout=out,stderr=err,
            creationflags=subprocess.CREATE_NO_WINDOW|subprocess.CREATE_NEW_PROCESS_GROUP)
    with prefix.with_suffix(".pid").open("x",encoding="ascii") as dest:
        print(proc.pid,file=dest)
    return prefix.name,proc


def daily_queue():
    p=(DAILY/"queue.sqlite").resolve()
    with sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=2) as db:
        return 1043-int(db.execute("select count(*) from progress").fetchone()[0])


def codal_window():
    with sqlite3.connect((CODAL/"archive.sqlite").resolve().as_uri()+"?mode=ro",uri=True,timeout=2) as db:
        recent=db.execute("SELECT count(*) FROM windows WHERE d1='2026-12-04' AND d2='2026-12-06'").fetchone()[0]
    return ("2023-12-06" if recent else "2026-12-04","2026-12-06")


def allowed(markers, now):
    if "manual_review" in markers:
        return "restricted"
    if any(now<crossing(markers[k]) for k in markers if k!="manual_review"):
        return "source_cooldown"
    return None


def main():
    import msvcrt

    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--enable-approved-public-resume",action="store_true",required=True)
    args=parser.parse_args()
    if not args.enable_approved_public_resume:
        return
    CONTROL.mkdir(exist_ok=True)
    with (CONTROL/"control.lock").open("a+b") as lk:
        try:
            lk.seek(0)
            msvcrt.locking(lk.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            emit("already_active")
            return
        run_loop()


def run_loop():
    emit("handoff_wait",interval=PERIOD,checks=144)
    streak={"daily":0,"codal":0,"intraday":0}
    last={"daily":0,"codal":0,"intraday":0}
    held={}
    launched={}
    checked={}
    for number in range(1,145):
        time.sleep(PERIOD)
        now=ts()
        snapshot={}
        for scope in ("intraday","daily","codal"):
            try:
                if scope in launched and launched[scope].poll() is None or active(SCRIPTS[scope]):
                    snapshot[scope]="running"
                    continue
                if shutil.disk_usage(ROOT).free<FLOOR:
                    snapshot[scope]="disk_reserve"
                    continue
                if scope in held:
                    snapshot[scope]=held[scope]
                    continue
                if scope=="daily":
                    blocked=allowed(meta(DAILY/"queue.sqlite","control"),now)
                    if blocked:
                        snapshot[scope]=blocked
                        continue
                    file=newest(DAILY,"market_*.stdout.jsonl")
                    rows,end=current_terminal(file,{"stopped","finished_batch"})
                    decision=daily_decision(rows,end,now,daily_queue())
                    snapshot[scope]=decision
                    if decision=="resume":
                        streak[scope]=0
                    elif decision=="resume_once" and streak[scope]>=1:
                        held[scope]="repeated_source_failure"
                        continue
                    elif decision!="resume_once":
                        continue
                    config=(DAILY,"market_",SCRIPTS[scope][0],["--enable-download","--apply","--limit","10","--spacing","45"])
                elif scope=="intraday":
                    file=newest(TICKS,"market_priority_resume_*.stdout.jsonl")
                    rows,end=current_terminal(file,{"stopped","end"})
                    decision=intraday_decision(rows,end,now)
                    snapshot[scope]=decision
                    if decision!="resume_once":
                        continue
                    if streak[scope]>=1:
                        held[scope]="repeated_source_failure"
                        continue
                    # Existing watchdog verifies one sample and honors access/TLS stops;
                    # its own lock prevents duplicate watch or acquisition.
                    config=(TICKS,"connectivity_watch_",SCRIPTS[scope][1],[])
                else:
                    blocked=allowed(meta(CODAL/"archive.sqlite","crawl_control"),now)
                    if blocked:
                        snapshot[scope]=blocked
                        continue
                    file=newest(CODAL,"codal_*.stdout.jsonl")
                    rows,end=current_terminal(file,{"stopped","finished","finished_with_gaps","paused"})
                    if end and restricted(end):
                        snapshot[scope]="restricted"
                        continue
                    if now-last[scope]<1800:
                        snapshot[scope]="batch_spacing"
                        continue
                    if end and end["event"]=="stopped" and last[scope]:
                        held[scope]=f"stopped_after_retry:{end.get('reason','unverified')}"
                        snapshot[scope]=held[scope]
                        continue
                    try:
                        socket.getaddrinfo("search.codal.ir",443,type=socket.SOCK_STREAM)
                    except socket.gaierror:
                        snapshot[scope]="dns_resolution"
                        continue
                    lo,hi=codal_window()
                    if lo=="2023-12-06" and end and end["event"]=="finished" and any(
                        r.get("event")=="started" and r.get("start")==lo for r in rows
                    ):
                        snapshot[scope]="window_traversal_finished"
                        continue
                    decision="resume"
                    config=(CODAL,"codal_",SCRIPTS[scope][0],["--start",lo,"--end",hi,"--max-requests","10"])
                prior=file.name if file else ""
                if prior and checked.get(scope)==prior:
                    snapshot[scope]="same_terminal_already_handled"
                    continue
                tag,proc=spawn(*config)
                last[scope]=now
                checked[scope]=prior
                launched[scope]=proc
                if decision=="resume_once":
                    streak[scope]+=1
                emit("resumed",scope=scope,tag=tag,pid=proc.pid,prior=prior)
                snapshot[scope]="launched"
            except (OSError,RuntimeError,sqlite3.Error,ValueError,KeyError) as exc:
                snapshot[scope]="guard_error:"+type(exc).__name__
        emit("checked",number=number,status=snapshot)
    emit("expired",reason="12_hour_safety_cap")


if __name__ == "__main__":
    main()

