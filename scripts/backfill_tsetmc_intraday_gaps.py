"""Resume a conservative, keyless TSETMC backfill of entirely absent symbol-sessions."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import http.client
import json
import shutil
import socket
import sqlite3
import ssl
import time
import urllib.error
import urllib.request
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

import jdatetime
import psycopg2
from psycopg2.extras import execute_values

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "artifacts" / "tsetmc_intraday_backfill_1000_20261206"
BASE = "https://cdn.tsetmc.com/api/"
ANCHOR = date(2026, 12, 6)
PILOT = ("46348559193224090", "7745894403636165", "2400322364771558")
FLOOR = 18 * 1024**3
HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
TABLE = "public.brsapi_intraday_trades"
next_call = 0.0


class StopRun(RuntimeError):
    pass


class EmptyOfficialSession(ValueError):
    """An explicit empty array is not proof of a no-trade session."""


def pg_cancel_category(error: Exception) -> str | None:
    """Classify PostgreSQL cancellations without emitting raw diagnostics."""
    if getattr(error, "pgcode", None) != "57014":
        return None
    message = getattr(getattr(error, "diag", None), "message_primary", None)
    if message == "canceling statement due to statement timeout":
        return "statement_timeout"
    if message == "canceling statement due to user request":
        return "external_cancel"
    return "query_canceled_unspecified"


def pg_write_failure_fields(error: Exception, stage: str) -> dict[str, str]:
    """Expose only fixed stages/category and the driver's five-character SQLSTATE."""
    stages = ("transaction_open", "cursor_open", "configure", "lock", "existing", "insert",
              "reconcile", "cursor_close", "commit")
    fields = {"pg_stage": stage if stage in stages else "unknown"}
    state = getattr(error, "pgcode", None)
    if isinstance(state, str) and len(state) == 5 and all(c in "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ" for c in state):
        fields["pg_sqlstate"] = state
    if state == "53400" and getattr(getattr(error, "diag", None), "message_primary", None) == (
        "tuple decompression limit exceeded by operation"
    ):
        fields["pg_kind"] = "decompression_limit"
    return fields


def note(event: str, **fields) -> None:
    print(json.dumps({"utc": datetime.utcnow().isoformat(timespec="seconds"),
                      "event": event, **fields}, ensure_ascii=True), flush=True)


class DirectHTTPSConnection(http.client.HTTPSConnection):
    """Try DNS addresses only before sending an HTTP request."""

    def connect(self):
        if self.host != "cdn.tsetmc.com" or self.port != 443 or self._tunnel_host:
            return super().connect()
        candidates = dict.fromkeys(socket.getaddrinfo(
            self.host, self.port, type=socket.SOCK_STREAM))
        last = None
        for family, socktype, proto, _, addr in list(candidates)[:3]:
            sock = socket.socket(family, socktype, proto)
            stage = "tcp"
            deadline = time.monotonic() + 6
            try:
                sock.settimeout(6)
                sock.connect(addr)
                stage = "tls"
                sock.settimeout(max(0.001, deadline - time.monotonic()))
                self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
                self.sock.settimeout(self.timeout)
                return
            except ssl.SSLError:
                sock.close()
                raise
            except OSError as exc:
                sock.close()
                last = exc
                note("source_connect_failed", stage=stage, kind=type(exc).__name__,
                     errno=exc.errno)
        if last is not None:
            raise last
        raise OSError("official data hostname has no HTTPS addresses")


class DirectHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(DirectHTTPSConnection, req, context=self._context)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise StopRun(f"Provider returned HTTP {code} redirect; no further requests")


def get(path: str) -> bytes:
    global next_call
    time.sleep(max(0.0, next_call - time.monotonic()))
    next_call = time.monotonic() + 2.5
    try:
        opener = urllib.request.build_opener(DirectHTTPSHandler(), NoRedirect())
        with opener.open(urllib.request.Request(BASE + path, headers=HEADERS), timeout=28) as f:
            if f.headers.get_content_type() == "text/html":
                raise StopRun("Provider returned HTML instead of data; no further requests")
            data = f.read(35_000_001)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 429):
            raise StopRun(f"Provider returned HTTP {e.code}; no further requests") from e
        note("source_http_error", status=e.code)
        raise
    except urllib.error.URLError as e:
        kind = type(e.reason).__name__
        note("source_url_error", kind=kind)
        if isinstance(e.reason, (TimeoutError, socket.gaierror, ConnectionError, ssl.SSLError)):
            # The connection never yielded an HTTP response. Do not mislabel a
            # symbol-session as failed due to a shared network outage.
            raise StopRun(f"official HTTPS unavailable before HTTP response ({kind}); queue preserved") from e
        raise
    if len(data) > 35_000_000:
        raise ValueError("provider payload larger than bound")
    return data


def db_connect():
    line = next(s for s in (ROOT / ".env").read_text(encoding="utf-8-sig").splitlines()
                if s.startswith("DATABASE_URL="))
    url = line.split("=", 1)[1].strip().strip('"').strip("'").replace("postgresql+asyncpg://", "postgresql://")
    u = urlsplit(url)
    if u.hostname not in {"localhost", "127.0.0.1", "::1"} or u.path != "/my_first_db":
        raise StopRun("configured database differs from audited local target")
    return psycopg2.connect(url, connect_timeout=7, application_name="temce_tsetmc_intraday_gaps",
                           options="-c statement_timeout=180000 -c lock_timeout=1500")


def normal(symbol: str) -> str:
    return symbol.translate(str.maketrans("يك", "یک")).replace("\u200c", "").strip()


def as_int(value) -> int:
    if isinstance(value, bool):
        raise ValueError("boolean numeric field")
    n = Decimal(str(value))
    if not n.is_finite() or n != n.to_integral_value():
        raise ValueError("noninteger numeric field")
    return int(n)


def market_day(day: date) -> dict:
    token = day.strftime("%Y%m%d")
    rows = json.loads(get("ClosingPrice/GetInstrmentsHistoryInDay/" + token))["closingPriceDailyHistoryWithInstDetails"]
    if not isinstance(rows, list):
        raise ValueError("official day has an invalid summary schema")
    if not rows:
        raise EmptyOfficialSession("official day summary is empty; trading status unverified")
    result = {}
    seen = set()
    for r in rows:
        i = str(r["insCode"])
        if not i.isdigit() or i in seen:
            raise ValueError("unexpected duplicate or invalid insCode")
        seen.add(i)
        if r.get("dEven") not in (0, None, int(token)):
            raise ValueError("official summary refers to another date")
        count, volume = as_int(r["zTotTran"]), as_int(r["qTotTran5J"])
        if count > 0 and volume > 0:
            result[i] = (str(r.get("lVal18AFC") or "").strip(),
                         str(r.get("lVal30") or "").strip(), count, volume)
    if not result:
        raise ValueError("no officially traded instruments")
    return result


def last_sessions() -> list[str]:
    days = set()
    for i in ("32097828799138957", "43685683301327984"):
        ref = json.loads(get("Index/GetIndexB2History/" + i))["indexB2"]
        if len(ref) < 1000:
            raise StopRun("official index calendar is incomplete")
        days.update(datetime.strptime(str(x["dEven"]), "%Y%m%d").date()
                    for x in ref if x.get("dEven") and x.get("xNivInuClMresIbs", 0) > 0)
    result = sorted((d for d in days if d <= ANCHOR), reverse=True)[:1000]
    if len(result) != 1000 or result[0] != ANCHOR:
        raise StopRun("could not pin the requested 1000 trading sessions")
    return [d.isoformat() for d in result]


def database_symbols(conn, ids=()) -> dict[str, set[str]]:
    query = "SELECT DISTINCT ins_id,symbol FROM " + TABLE + " WHERE ins_id IS NOT NULL AND ins_id<>''"
    with conn, conn.cursor() as c:
        c.execute("SET TRANSACTION READ ONLY")
        if ids:
            c.execute(query + " AND ins_id=ANY(%s)", (list(ids),))
        else:
            c.execute(query)
        out = {}
        for i, sym in c:
            if i.isdigit() and sym:
                out.setdefault(i, set()).add(sym)
    return out


def database_symbols_incremental(conn, st: sqlite3.Connection) -> dict[str, set[str]]:
    st.executescript("""
      CREATE TABLE IF NOT EXISTS known_parts(start TEXT PRIMARY KEY, stop TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS known_symbols(i TEXT, sym TEXT, PRIMARY KEY(i,sym));
    """)
    with conn, conn.cursor() as c:
        c.execute("SET TRANSACTION READ ONLY")
        c.execute("SELECT range_start::date,range_end::date "
                  "FROM timescaledb_information.chunks WHERE hypertable_schema='public' "
                  "AND hypertable_name='brsapi_intraday_trades' ORDER BY range_start DESC")
        periods = c.fetchall()
    if not periods or any(a is None or b is None or a >= b for a,b in periods):
        raise StopRun("could not enumerate deployed Timescale date partitions")
    for pos, (a,b) in enumerate(periods,1):
        key = a.isoformat()
        if st.execute("SELECT 1 FROM known_parts WHERE start=? AND stop=?", (key,b.isoformat())).fetchone():
            continue
        with conn, conn.cursor() as c:
            c.execute("SET TRANSACTION READ ONLY")
            c.execute("SELECT DISTINCT ins_id,symbol FROM " + TABLE
                      + " WHERE gregorian_date >= %s AND gregorian_date < %s "
                        "AND ins_id IS NOT NULL AND ins_id<>''", (a,b))
            rows = [(i,s) for i,s in c if i.isdigit() and s]
        st.executemany("INSERT OR IGNORE INTO known_symbols VALUES(?,?)", rows)
        st.execute("INSERT OR REPLACE INTO known_parts VALUES(?,?)", (key,b.isoformat()))
        st.commit()
        if pos == 1 or pos % 10 == 0 or pos == len(periods):
            note("census", partitions_done=pos, partitions_total=len(periods), last_partition=key)
    out = {}
    for i, sym in st.execute("SELECT i,sym FROM known_symbols"):
        out.setdefault(i, set()).add(sym)
    return out


def already(cur, ins: str, aliases: list[str], day: date) -> bool:
    cur.execute("SELECT EXISTS(SELECT 1 FROM " + TABLE
                + " WHERE gregorian_date=%s AND (ins_id=%s OR "
                  "((ins_id IS NULL OR ins_id='') AND symbol=ANY(%s))))",
                (day, ins, aliases))
    return bool(cur.fetchone()[0])


def prepare_ticks(payload: bytes, ins: str, day: date, ref_count: int, ref_volume: int):
    rows = json.loads(payload, parse_float=Decimal)["tradeHistory"]
    if not isinstance(rows, list) or not rows:
        raise ValueError("empty trade feed")
    d = int(day.strftime("%Y%m%d"))
    valid = set()
    for r in rows:
        if r.get("dEven") not in (0, None, d) or r.get("insCode") not in (None, 0, "0", ins, int(ins)):
            raise ValueError("trade feed returned another date or instrument")
        canceled = as_int(r["canceled"])
        if canceled not in (0, 1):
            raise ValueError("unknown cancellation status")
        if canceled:
            continue
        row, h, v = map(as_int, (r["nTran"], r["hEven"], r["qTitTran"]))
        price = Decimal(str(r["pTran"]))
        ts = f"{h:06d}"
        datetime.strptime(ts, "%H%M%S")
        if min(row, v) < 1 or max(row, v) > 2147483647 or not price.is_finite() or price <= 0:
            raise ValueError("trade exceeds safe schema bounds")
        valid.add((row, ts, v, price))
    if len(valid) != ref_count or sum(r[2] for r in valid) != ref_volume:
        raise ValueError(f"official reconciliation mismatch: {len(valid)}/{ref_count}, "
                         f"{sum(r[2] for r in valid)}/{ref_volume}")
    return sorted(valid, key=lambda x: (x[1], x[0], x[2], x[3]))


def archive(day: date, ins: str, raw: bytes) -> str:
    digest = hashlib.sha256(raw).hexdigest()
    d = OUT / "raw" / day.isoformat()
    d.mkdir(exist_ok=True, parents=True)
    file = d / f"{ins}.{digest[:16]}.json.gz"
    if not file.exists():
        temp = file.with_suffix(".tmp")
        temp.write_bytes(gzip.compress(raw, mtime=0))
        temp.replace(file)
    return digest


def insert(conn, day: date, ins: str, aliases: list[str], sym: str, rows) -> int:
    jalali = jdatetime.date.fromgregorian(date=day).strftime("%Y-%m-%d")
    args = []
    for row, ts, v, price in rows:
        key = hashlib.sha256(f"tsetmc:official:v1|{ins}|{day}|{row}|{ts}|{v}|{price.normalize():f}".encode()).hexdigest()
        clock = f"{ts[:2]}:{ts[2:4]}:{ts[4:]}"
        args.append((sym, day, jalali, jalali, ins, row, clock, v, price, False, key))
    stage = "transaction_open"
    try:
        with conn:
            stage = "cursor_open"
            with conn.cursor() as cur:
                stage = "configure"
                cur.execute("SET LOCAL statement_timeout='55s'")
                stage = "lock"
                cur.execute("LOCK TABLE ONLY " + TABLE + " IN SHARE ROW EXCLUSIVE MODE NOWAIT")
                stage = "existing"
                if already(cur, ins, aliases, day):
                    inserted = 0
                else:
                    stage = "insert"
                    execute_values(cur, "INSERT INTO " + TABLE
                                   + ' (symbol,gregorian_date,trade_date,shamsi_date,ins_id,"row",time,volume,price,canceled,source_key) VALUES %s',
                                   args, page_size=1000)
                    stage = "reconcile"
                    cur.execute("SELECT count(*),coalesce(sum(volume),0) FROM " + TABLE
                                + " WHERE gregorian_date=%s AND ins_id=%s", (day, ins))
                    if cur.fetchone() != (len(rows), sum(r[2] for r in rows)):
                        raise ValueError("write reconciliation mismatch; rolled back")
                    inserted = len(rows)
                stage = "cursor_close"
            stage = "commit"
    except psycopg2.Error as error:
        try:
            note("db_write_failed", **pg_write_failure_fields(error, stage))
        except OSError:
            pass  # A failed diagnostic write must not replace the database exception.
        raise
    return inserted


def process(conn, raw_day: str, i: str, sym: str, aliases: list[str], count: int, volume: int):
    if shutil.disk_usage(ROOT).free < FLOOR:
        raise StopRun("disk reserve reached; resume after adding space")
    day = date.fromisoformat(raw_day)
    with conn, conn.cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        if already(cur, i, aliases, day):
            return "present", 0, ""
    raw = get(f"Trade/GetTradeHistory/{i}/{day:%Y%m%d}/false")
    digest = archive(day, i, raw)  # Keep raw payloads even when reconciliation fails.
    rows = prepare_ticks(raw, i, day, count, volume)
    n = insert(conn, day, i, aliases, sym, rows)
    return ("inserted" if n else "present"), n, digest


def preferred(aliases: set[str], official: str) -> str | None:
    if len({normal(x) for x in aliases}) != 1:
        return None  # conflicting names for the same ID: leave for manual audit
    if official in aliases:
        return official
    return sorted(aliases, key=lambda s: (s != normal(s), s))[0]


def run(mode: str) -> int:
    OUT.mkdir(exist_ok=True, parents=True)
    import msvcrt
    with (OUT / "run.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as e:
            raise StopRun("worker is already running") from e
        with sqlite3.connect(OUT / "state.sqlite", timeout=60) as st:
            try:
                if st.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower() != "wal":
                    raise StopRun("could not enable WAL for progress ledger")
                return run_with_ledger(mode, st)
            except sqlite3.Error as e:
                raise StopRun(f"progress ledger error: {e}; stored trades will be checked on resume") from e


def run_with_ledger(mode: str, st: sqlite3.Connection) -> int:
    st.executescript("""
      CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS day_scan(d TEXT PRIMARY KEY, status TEXT NOT NULL, message TEXT);
      CREATE TABLE IF NOT EXISTS day_scan_all(d TEXT PRIMARY KEY, status TEXT NOT NULL, message TEXT);
      CREATE TABLE IF NOT EXISTS official_symbols(d TEXT,i TEXT,symbol TEXT NOT NULL,
      issuer_name TEXT NOT NULL,status TEXT NOT NULL,PRIMARY KEY(d,i));
      CREATE TABLE IF NOT EXISTS jobs(d TEXT,i TEXT,sym TEXT,aliases TEXT,count INTEGER,volume INTEGER,
      status TEXT NOT NULL DEFAULT 'queued', inserted INTEGER DEFAULT 0, message TEXT, PRIMARY KEY(d,i));
      CREATE INDEX IF NOT EXISTS jobs_status_order ON jobs(status,d DESC,count DESC,i);
      CREATE INDEX IF NOT EXISTS jobs_symbol_status_order ON jobs(i,status,d DESC);
      CREATE TABLE IF NOT EXISTS priority_rank(i TEXT PRIMARY KEY, rank INTEGER NOT NULL, trades INTEGER NOT NULL);
    """)
    return run_locked(mode, st)


def rank_market(days, st):
    ranks = st.execute("SELECT i FROM priority_rank ORDER BY rank").fetchall()
    if ranks:
        return [r[0] for r in ranks]
    counts = {}
    for d in days[:5]:
        try:
            stats = market_day(date.fromisoformat(d))
        except StopRun:
            raise
        except Exception as e:
            note("priority_source_error",day=d,kind=type(e).__name__)
            continue
        for i, (_, _, count, _) in stats.items():
            counts[i] = counts.get(i, 0) + count
    if not counts:
        raise StopRun("could not validate official priority ranking")
    ids = sorted(counts, key=lambda i:(-counts[i], i))[:50]
    st.executemany("INSERT INTO priority_rank VALUES(?,?,?)",
                   [(i, n, counts[i]) for n,i in enumerate(ids,1)])
    st.commit()
    note("priority_ready",ranked_symbols=len(ids),basis="trades_in_latest_up_to_five_sessions",
         first_ids=ids[:5])
    return ids


def early_ranked(conn, st, ranked, day):
    if st.execute("SELECT 1 FROM meta WHERE k='priority_first_batch_done'").fetchone():
        return
    for i in ranked[:3]:
        job = st.execute("SELECT d,i,sym,aliases,count,volume FROM jobs WHERE d=? AND i=? AND status='queued'",
                         (day,i)).fetchone()
        if job is None:
            continue
        d,i,sym,aliases,n,v = job
        try:
            status, num, digest = process(conn,d,i,sym,json.loads(aliases),n,v)
            st.execute("UPDATE jobs SET status=?,inserted=?,message=? WHERE d=? AND i=?",
                       (status,num,digest,d,i))
            st.commit()
            note(status,day=d,ins_id=i,symbol=sym,rows=num,priority=True)
        except StopRun:
            raise
        except Exception as e:
            note("priority_sample_pending",day=d,ins_id=i,kind=type(e).__name__)
    st.execute("INSERT INTO meta VALUES('priority_first_batch_done','yes')")
    st.commit()


def run_locked(mode: str, st: sqlite3.Connection) -> int:
    conn = db_connect()
    all_market = mode in {"run-all","pilot-all"}
    pilot = mode in {"pilot","pilot-all"}
    scan_table = "day_scan_all" if all_market else "day_scan"
    try:
        if pilot:
            days = [ANCHOR.isoformat()]
            known = {} if all_market else database_symbols(conn, PILOT)
        else:
            saved = st.execute("SELECT v FROM meta WHERE k='sessions'").fetchone()
            days = json.loads(saved[0]) if saved else last_sessions()
            st.execute("INSERT OR REPLACE INTO meta VALUES('sessions',?)", (json.dumps(days),))
            st.commit()
            saved_map = st.execute("SELECT v FROM meta WHERE k='known_ids'").fetchone()
            if all_market:
                known = {}
            elif saved_map:
                known = {i: set(a) for i, a in json.loads(saved_map[0]).items()}
            else:
                known = database_symbols_incremental(conn, st)
                st.execute("INSERT INTO meta VALUES('known_ids',?)",
                           (json.dumps({i: sorted(a) for i, a in known.items()}),))
                st.commit()
        note("start", mode=mode, sessions=len(days), start=days[-1], end=days[0],
             eligible_ids="all verified official IDs" if all_market else len(known),
             ambiguous_ids=sum(len({normal(s) for s in a})!=1 for a in known.values()))
        ranked = rank_market(days,st) if mode=="run-all" else []
        if ranked:
            early_ranked(conn,st,ranked,days[0])
        cursor_key = f"{scan_table}_deferred_after"
        saved_cursor = st.execute("SELECT v FROM meta WHERE k=?", (cursor_key,)).fetchone()
        start_at = days.index(saved_cursor[0]) + 1 if (
            not pilot and saved_cursor and saved_cursor[0] in days) else 0
        scan_days = list(enumerate(days, 1))
        def scan_sessions(retry: bool):
            failures = empty_streak = 0
            queue = []
            for j, d in scan_days[start_at:] + scan_days[:start_at]:
                if not pilot:
                    seen = st.execute(f"SELECT status FROM {scan_table} WHERE d=?", (d,)).fetchone()
                    if seen and (seen[0] == "ok" or (not retry and seen[0] == "failed")):
                        continue
                try:
                    day = date.fromisoformat(d)
                    ref = market_day(day)
                    with conn, conn.cursor() as cur:
                        cur.execute("SET TRANSACTION READ ONLY")
                        cur.execute("SELECT DISTINCT ins_id,symbol FROM " + TABLE
                                    + " WHERE gregorian_date=%s", (day,))
                        have = list(cur)
                    have_ids = {i for i, s in have if i}
                    unidentified_names = {normal(s) for i, s in have if not i and s}
                    queue, names = [], []
                    unscoped = ambiguous = 0
                    for i, (off, title, count, volume) in ref.items():
                        if all_market:
                            state = ("present" if i in have_ids else "unresolved" if
                                     (not off or normal(off) in unidentified_names) else "eligible")
                            names.append((d,i,off,title,state))
                            if state == "unresolved":
                                ambiguous += 1
                            if state != "eligible":
                                continue
                            sym = normal(off)
                            aliases = sorted({off, sym, sym.translate(str.maketrans("یک", "يك"))})
                        else:
                            if i not in known:
                                unscoped += 1
                                continue
                            a = known[i]
                            if i in have_ids or any(normal(s) in unidentified_names for s in a):
                                continue
                            sym = preferred(a, off)
                            if sym is None:
                                ambiguous += 1
                                continue
                            aliases = sorted(a | ({off} if off and normal(off)==normal(sym) else set()))
                        queue.append((d, i, sym, json.dumps(aliases), count, volume))
                    if all_market:
                        st.executemany("INSERT OR REPLACE INTO official_symbols VALUES(?,?,?,?,?)", names)
                        if mode == "pilot-all":
                            # Check three small new symbol-sessions without opening an unbounded run.
                            queue = sorted((x for x in queue if x[4]>=10 and x[1] not in PILOT),
                                           key=lambda x:(x[4],x[1]))[:3]
                        st.executemany(
                            "INSERT INTO jobs(d,i,sym,aliases,count,volume) VALUES(?,?,?,?,?,?) "
                            "ON CONFLICT(d,i) DO UPDATE SET sym=excluded.sym,aliases=excluded.aliases,"
                            "count=excluded.count,volume=excluded.volume WHERE jobs.status='queued'", queue)
                    else:
                        st.executemany("INSERT OR IGNORE INTO jobs(d,i,sym,aliases,count,volume) VALUES(?,?,?,?,?,?)", queue)
                    if not pilot:
                        st.execute(f"INSERT OR REPLACE INTO {scan_table} VALUES(?, 'ok', ?)",
                                   (d, json.dumps({"official": len(ref), "unscoped": unscoped,
                                                   "ambiguous": ambiguous, "queued": len(queue)})))
                    st.commit()
                    failures = 0
                    empty_streak = 0
                    note("scan_day", day=d, ordinal=j, retry=retry, official=len(ref), queued=len(queue), outside_eligible=unscoped,
                         ambiguous=ambiguous)
                except (StopRun, sqlite3.Error):
                    raise
                except EmptyOfficialSession as e:
                    empty_streak += 1
                    record = str(e)
                    st.execute(f"INSERT OR REPLACE INTO {scan_table} VALUES(?, 'failed', ?)", (d, record))
                    st.commit()
                    note("scan_error", day=d, retry=retry, kind=type(e).__name__, reason=record)
                    if pilot:
                        raise StopRun(record) from e
                    if empty_streak >= 6:
                        st.execute("INSERT INTO meta VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                                   (cursor_key, d))
                        st.commit()
                        note("scan_deferred", day=d, reason="six empty official summaries; using only previously verified jobs")
                        break
                except Exception as e:
                    empty_streak = 0
                    failures += 1
                    st.execute(f"INSERT OR REPLACE INTO {scan_table} VALUES(?, 'failed', ?)", (d, type(e).__name__))
                    st.commit()
                    note("scan_error", day=d, retry=retry, kind=type(e).__name__)
                    if pilot or failures >= 6:
                        raise StopRun("official session discovery failed repeatedly") from e
            return queue

        queue = scan_sessions(retry=False)
        where = "status='queued'"
        params = ()
        if mode == "pilot":
            where += " AND d=? AND i IN (?,?,?)"
            params = (ANCHOR.isoformat(), *PILOT)
        if all_market:
            where += " AND EXISTS (SELECT 1 FROM official_symbols n WHERE n.d=jobs.d AND n.i=jobs.i AND n.status='eligible')"
        if mode == "pilot-all":
            if not queue:
                raise StopRun("no identified missing symbols with official names in sample")
            where += " AND d=? AND i IN (" + ",".join("?" for _ in queue) + ")"
            params = (ANCHOR.isoformat(), *(x[1] for x in queue))
        def log_queue(retry: bool):
            totals = st.execute("SELECT count(*),coalesce(sum(count),0) FROM jobs WHERE " + where,
                                params).fetchone()
            note("queued", mode=mode, jobs=totals[0], expected_ticks=totals[1], retry=retry)

        def next_jobs():
            def emit(extra="", args=()):
                while True:
                    batch = st.execute("SELECT d,i,sym,aliases,count,volume FROM jobs WHERE "
                                       + where + extra + " ORDER BY d DESC,count DESC,i LIMIT 400",
                                       params+args).fetchall()
                    if not batch:
                        return
                    yield from batch
            for i in ranked:
                yield from emit(" AND i=?", (i,))
            if ranked:
                yield from emit(" AND NOT EXISTS (SELECT 1 FROM priority_rank p WHERE p.i=jobs.i)")
            else:
                yield from emit()

        def failed_jobs_once():
            # Stable rowid pagination: a row that fails again stays failed but is
            # never picked twice in this pass. Resume still drains queued jobs first.
            last_row = 0
            retry_where = where.replace("status='queued'", "status='failed'", 1)
            while True:
                batch = st.execute(
                    "SELECT rowid,d,i,sym,aliases,count,volume FROM jobs WHERE "
                    + retry_where + " AND rowid>? ORDER BY rowid LIMIT 400",
                    params + (last_row,)).fetchall()
                if not batch:
                    return
                for last_row, *job in batch:
                    yield job

        def drain(jobs, retry: bool = False):
            failures = 0
            for d,i,sym,aliases,n,v in jobs:
                try:
                    status, n_inserted, digest = process(conn,d,i,sym,json.loads(aliases),n,v)
                except StopRun:
                    raise
                except Exception as e:
                    failures += 1
                    msg = str(e) if isinstance(e, ValueError) else type(e).__name__
                    st.execute("UPDATE jobs SET status='failed',message=? WHERE d=? AND i=?", (msg,d,i))
                    st.commit()
                    cancel_kind = pg_cancel_category(e)
                    extra = {"pg_cancel_kind": cancel_kind} if cancel_kind is not None else {}
                    note("job_failed",day=d,ins_id=i,reason=msg,retry=retry,**extra)
                    if failures >= 12:
                        raise StopRun("stopped after repeated failures")
                else:
                    st.execute("UPDATE jobs SET status=?,inserted=?,message=? WHERE d=? AND i=?",
                               (status,n_inserted,digest,d,i))
                    st.commit()
                    note(status,day=d,ins_id=i,symbol=sym,rows=n_inserted,retry=retry)
                    failures = 0
        log_queue(retry=False)
        drain(next_jobs())
        if not pilot:
            note("retry_pass_start", mode=mode)
            # Retry missing/failed summaries only after the original trade queue.
            # Drain any newly verified work, then make one pass over failed jobs.
            scan_sessions(retry=True)
            log_queue(retry=True)
            drain(next_jobs(), retry=True)
            drain(failed_jobs_once(), retry=True)
            note("retry_pass_end", mode=mode)
        counts = st.execute("SELECT status,count(*),sum(inserted) FROM jobs GROUP BY status").fetchall()
        scans = st.execute(f"SELECT status,count(*) FROM {scan_table} GROUP BY status").fetchall()
        ambiguous = sum(json.loads(message).get("ambiguous", 0) for (message,) in
                        st.execute(f"SELECT message FROM {scan_table} WHERE status='ok'"))
        ok_days = {d for (d,) in st.execute(f"SELECT d FROM {scan_table} WHERE status='ok'")}
        unverified_days = sum(d not in ok_days for d in days) if not pilot else 0
        note("end", mode=mode, totals=counts, day_scans=scans, unverified_days=unverified_days,
             ambiguous_symbol_sessions=ambiguous)
        incomplete = (unverified_days or ambiguous or any(status in {"failed","queued"} for status, *_ in counts)
                      or any(status != "ok" for status, *_ in scans))
        return 2 if incomplete else 0
    finally:
        conn.close()


def probe(day: date, ins: str | None = None) -> int:
    """Verify one complete symbol-day from the official source, without writes."""
    ref = market_day(day)
    if ins is None:
        ins = min(ref, key=lambda i: (ref[i][2], i) if ref[i][2] >= 10 else (2**31, i))
    if ins not in ref:
        raise StopRun("specified instrument is not in the official day summary")
    sym, _, count, volume = ref[ins]
    raw = get(f"Trade/GetTradeHistory/{ins}/{day:%Y%m%d}/false")
    rows = prepare_ticks(raw, ins, day, count, volume)
    note("probe_verified", day=day.isoformat(), ins_id=ins, symbol=sym,
         rows=len(rows), volume=sum(r[2] for r in rows), market_instruments=len(ref))
    return 0


def main() -> int:
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=["pilot", "run", "pilot-all", "run-all", "probe"])
    p.add_argument("--day", type=date.fromisoformat, default=ANCHOR)
    p.add_argument("--ins")
    args = p.parse_args()
    if args.mode != "probe" and (args.day != ANCHOR or args.ins is not None):
        p.error("--day and --ins are supported by probe only")
    if args.ins is not None and (not args.ins.isascii() or not args.ins.isdigit()):
        p.error("--ins must be the numeric official insCode")
    try:
        if args.mode == "probe":
            try:
                return probe(args.day, args.ins)
            except (OSError, KeyError, ValueError) as e:
                note("probe_failed", day=args.day.isoformat(), kind=type(e).__name__)
                return 2
        return run(args.mode)
    except StopRun as e:
        note("stopped",reason=str(e))
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
