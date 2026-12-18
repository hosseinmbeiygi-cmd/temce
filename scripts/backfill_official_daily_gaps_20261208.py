"""Append raw official TSETMC daily history without replacing market data."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json

try:
    import msvcrt
except ImportError:  # POSIX
    msvcrt = None
import shutil
import sqlite3
import time
from collections import Counter, defaultdict
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from urllib import error, request
from zoneinfo import ZoneInfo

import backfill_tsetmc_intraday_gaps as intraday
import import_local_tseclient_daily as local
import jdatetime
import materialize_tsetmc_daily_pilot as official
import psycopg2
from psycopg2.extras import execute_values

OUT = official._ROOT / "artifacts" / "tsetmc_daily_gap_backfill_20261208"
FLOOR = 18 * 1024**3
TEHRAN = ZoneInfo("Asia/Tehran")
MAIN = ("عیار", "فولاد", "شستا", "شپنا", "سیدکو", "مدیر", "خودرو")


def event(event_name, **fields):
    print(json.dumps({"event": event_name, "utc": datetime.now(UTC).isoformat(), **fields}, ensure_ascii=True),
          flush=True)


def load_identities():
    p = official._ARCHIVE / "catalog.raw.txt.gz"
    with gzip.open(p, "rb") as f:
        raw = f.read(official._MAX_FILE + 1)
    if len(raw) > official._MAX_FILE or hashlib.sha256(raw).hexdigest() != local.EXPECTED_HASH:
        raise ValueError("catalog_integrity_failed")
    by_ticker = defaultdict(set)
    by_isin = defaultdict(set)
    verified = {}
    for line in raw.decode("utf-8-sig").split(";"):
        if not line.strip():
            continue
        p = line.split(",")
        if len(p) != 18 or not official._ID.fullmatch(p[0]) or p[0] in verified:
            raise ValueError("catalog_row_identity_invalid")
        if official._ISIN.fullmatch(p[1]) and p[5].strip() and p[6].strip():
            row = (p[0], p[1], official._symbol(p[5]), p[4], p[3], official._symbol(p[6]))
            verified[p[0]] = row
            by_ticker[local.norm(p[5])].add(p[0])
            by_isin[p[1]].add(p[0])
    return verified, by_ticker, by_isin


def decode(b, ident, stamp):
    code, isin, symbol, *_ = ident
    digest = hashlib.sha256(b).hexdigest()
    endpoint = official._SERIES_URL.format(code)
    items = json.loads(b, parse_float=Decimal).get("closingPriceDaily")
    if not isinstance(items, list) or not items:
        raise ValueError("missing_or_empty_official_series")
    today = stamp.astimezone(TEHRAN).date()
    dates = set()
    counted = Counter()
    raw = {}
    rows = []
    for item in items:
        if not isinstance(item, dict) or str(item.get("insCode")) != code:
            raise ValueError("official_series_contains_wrong_inscode")
        d = official._date(item.get("dEven"))
        if d in dates or d > today:
            raise ValueError("official_series_contains_duplicate_or_future_date")
        dates.add(d)
        count = official._integer(item.get("zTotTran"))
        volume = official._integer(item.get("qTotTran5J"))
        if bool(count) != bool(volume):
            raise ValueError("official_count_and_volume_disagree")
        if not count or d == today:
            counted["untraded_or_current_session_skipped"] += 1
            continue
        try:
            clock = official._clock(item.get("hEven"))
            *prices, value = official._prices(item)
        except official.ArchiveError:
            counted["invalid_ohlc_or_clock_withheld"] += 1
            continue
        jdate = jdatetime.date.fromgregorian(date=d).strftime("%Y-%m-%d")
        raw[d] = local.Bar(d, jdate, tuple(prices), volume, value, count)
        rows.append((code, d, isin, symbol, clock, *prices, count, volume, value, endpoint,
                     digest, local.EXPECTED_HASH, stamp))
    if not rows:
        raise ValueError("no_traded_days_eligible")
    return raw, rows, digest, counted


def scoped_conn():
    conn = local.sql_connection()
    with conn, conn.cursor() as x:
        x.execute("SET LOCAL statement_timeout='4s'")
        x.execute("SELECT current_database(),inet_server_port(),to_regclass('public.temce_tsetmc_daily_archive')")
        db, port, relation = x.fetchone()
        if (db, port, bool(relation)) != ("my_first_db", 5432, True):
            conn.close()
            raise RuntimeError("daily_target_not_audited")
    return conn


def fetch(ident):
    endpoint = official._SERIES_URL.format(ident[0])
    op = request.build_opener(intraday.NoRedirect())
    with op.open(request.Request(endpoint, headers=intraday.HEADERS), timeout=15) as page:
        if page.status != 200 or page.headers.get_content_type() != "application/json" or page.geturl() != endpoint:
            raise RuntimeError("non_official_or_unexpected_response")
        body = page.read(official._MAX_FILE + 1)
    if len(body) > official._MAX_FILE:
        raise RuntimeError("source_response_too_large")
    return body


def select_requested(eligible, requested):
    """Fail closed rather than silently broaden a focused official request."""
    if not requested:
        return eligible
    selected = [row for row in eligible if row[1] in requested]
    if {row[1] for row in selected} != set(requested):
        raise RuntimeError("requested_instrument_not_exactly_eligible")
    return selected


def _lock_nonblocking(stream) -> None:
    """Acquire an exclusive non-blocking lock using the host OS API."""
    if msvcrt is not None:
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        return

    import fcntl

    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--limit", type=int, default=2)
    p.add_argument("--spacing", type=int, default=30)
    p.add_argument("--enable-download", action="store_true")
    p.add_argument("--only-ins-code", action="append", default=[], help="Repeat for up to five exact TSETMC instrument IDs")
    args = p.parse_args()
    if (
        len(args.only_ins_code) > 5
        or len(args.only_ins_code) != len(set(args.only_ins_code))
        or any(not official._ID.fullmatch(code) for code in args.only_ins_code)
    ):
        p.error("provide at most five distinct exact official instrument codes")
    if not args.enable_download or not 1 <= args.limit <= 120 or not 12 <= args.spacing <= 120:
        p.error("explicit enable_download, bounded limit and spacing are required")
    OUT.mkdir(exist_ok=True, parents=True)
    with (OUT / "active.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            _lock_nonblocking(lock)
        except OSError:
            event("stopped", reason="another_daily_worker")
            return 2
        with closing(sqlite3.connect(OUT / "queue.sqlite", timeout=5)) as db, closing(scoped_conn()) as conn:
            db.executescript("""CREATE TABLE IF NOT EXISTS progress(code TEXT PRIMARY KEY, day TEXT, digest TEXT);
                               CREATE TABLE IF NOT EXISTS control(key TEXT PRIMARY KEY,value TEXT);
                               CREATE TABLE IF NOT EXISTS held(code TEXT PRIMARY KEY, touched TEXT);
                               CREATE TABLE IF NOT EXISTS downloaded(code TEXT PRIMARY KEY, stamp TEXT, digest TEXT);""")
            previous = db.execute("SELECT value FROM control WHERE key='pause_until'").fetchone()
            if previous and datetime.now(UTC) < datetime.fromisoformat(previous[0]):
                event("stopped", reason="official_cooldown", until=previous[0])
                return 2
            if db.execute("SELECT 1 FROM control WHERE key='manual_review'").fetchone():
                event("stopped", reason="official_source_requires_review")
                return 2
            official_rows, tickers, isins = load_identities()
            with conn, conn.cursor() as cur:
                cur.execute("SET LOCAL statement_timeout='7s'")
                cur.execute("SELECT id,l18,isin,l30 FROM public.instrument_master")
                master = {str(i): (n, s, cn) for i, n, s, cn in cur.fetchall()}
            master_tickers = defaultdict(set)
            for i, (ticker, _, _) in master.items():
                if ticker:
                    master_tickers[local.norm(ticker)].add(i)
            eligible = []
            for code, (ticker, isin, company) in master.items():
                ident = official_rows.get(code)
                k = local.norm(ticker) if ticker else ""
                if (ident and k and ident[1] == isin and k == local.norm(ident[2])
                    and tickers[k] == master_tickers[k] == {code} and isins[isin] == {code}
                    and (not company or local.norm(company) == local.norm(ident[5]))):
                    priority = MAIN.index(ident[2]) if ident[2] in MAIN else len(MAIN)
                    eligible.append((priority, code, ticker, ident))
            market_eligible_count = len(eligible)
            eligible = select_requested(eligible, args.only_ins_code)
            done = {code for code, in db.execute("SELECT code FROM progress")}
            held = dict(db.execute("SELECT code,touched FROM held"))
            pending = [x for x in sorted(eligible, key=lambda x: (x[1] in held, held.get(x[1], ""), x[0], x[1]))
                       if x[1] not in done]
            event("started", catalog=len(official_rows), canonical_eligible=len(eligible),
                  canonical_unverified=len(master) - market_eligible_count,
                  previous_commits=len(done & set(args.only_ins_code)) if args.only_ins_code else len(done),
                  focused_scope=bool(args.only_ins_code),
                  queued=len(pending), selected=min(len(pending), args.limit), apply=args.apply)
            total = Counter()
            for ix, (_, code, ticker, ident) in enumerate(pending[:args.limit]):
                if shutil.disk_usage(official._ROOT).free < FLOOR:
                    event("stopped", reason="disk_floor", counts=dict(total))
                    return 2
                if ix:
                    time.sleep(args.spacing)
                try:
                    stamp = datetime.now(UTC)
                    existing = db.execute("SELECT stamp,digest FROM downloaded WHERE code=?", (code,)).fetchone()
                    body = None
                    if existing:
                        cache_stamp, cache_digest = existing
                        old_stamp = datetime.fromisoformat(cache_stamp)
                        if stamp - old_stamp <= timedelta(days=2) and official._SHA256.fullmatch(cache_digest):
                            try:
                                body = official._read(OUT.resolve(), f"{code}.{cache_digest}.json.gz",
                                                      compressed=True, sha256=cache_digest)
                                stamp = old_stamp
                            except (ValueError, OSError):
                                pass
                    if body is None:
                        body = fetch(ident)
                except error.HTTPError as ex:
                    if ex.code in (401, 403, 429):
                        val = (datetime.now(UTC) + timedelta(hours=24)).isoformat()
                        field = "pause_until" if ex.code == 429 else "manual_review"
                        if field == "pause_until":
                            from backfill_codal_public_archive import cooldown_until
                            val = cooldown_until(ex.headers.get("Retry-After"), datetime.now(UTC)).isoformat()
                        with db:
                            db.execute("INSERT OR REPLACE INTO control VALUES (?,?)",(field,val))
                    elif ex.code >= 500:
                        with db:
                            db.execute("INSERT OR REPLACE INTO control VALUES (?,?)",
                                       ("pause_until",(datetime.now(UTC)+timedelta(minutes=15)).isoformat()))
                    event("stopped", reason="official_http_error", status=ex.code, counts=dict(total))
                    return 2
                except (OSError, RuntimeError) as ex:
                    with db:
                        key = "manual_review" if isinstance(ex, RuntimeError) else "pause_until"
                        db.execute("INSERT OR REPLACE INTO control VALUES (?,?)",
                                   (key,(datetime.now(UTC)+timedelta(minutes=15)).isoformat()))
                    event("stopped", reason="transport_or_unverified_response", kind=type(ex).__name__, counts=dict(total))
                    return 2
                try:
                    raw, rows, digest, tally = decode(body, ident, stamp)
                except (ValueError, TypeError, AttributeError, ArithmeticError) as ex:
                    with db:
                        db.execute("INSERT OR REPLACE INTO held VALUES (?,?)",(code,datetime.now(UTC).isoformat()))
                    event("withheld", ins_code=code, symbol=ticker, reason=type(ex).__name__)
                    continue
                name = OUT / f"{code}.{digest}.json.gz"
                if not name.is_file():
                    packed = gzip.compress(body, compresslevel=3, mtime=0)
                    with name.open("xb") as f:
                        f.write(packed)
                with db:
                    db.execute("INSERT OR REPLACE INTO downloaded VALUES (?,?,?)",(code,stamp.isoformat(),digest))
                try:
                    with conn, conn.cursor() as cur:
                        cur.execute("SET TRANSACTION " + ("READ WRITE" if args.apply else "READ ONLY"))
                        cur.execute("SET LOCAL statement_timeout='18s'")
                        cur.execute("SET LOCAL lock_timeout='1.5s'")
                        if args.apply:
                            cur.execute("SELECT pg_try_advisory_xact_lock(5822268194301)")
                            if not cur.fetchone()[0]:
                                raise RuntimeError("daily_import_busy")
                            cur.execute("LOCK TABLE public.brsapi_historical_daily, public.brsapi_candlesticks "
                                        "IN SHARE ROW EXCLUSIVE MODE")
                        h, c = local.plan(cur, ident, ticker, raw, {}, tally)
                        tally["official_days_valid"] = len(raw)
                        tally["history_gaps"] = len(h)
                        tally["raw_chart_gaps"] = len(c)
                        if args.apply:
                            archive = execute_values(cur, official.INSERT_SQL, rows, page_size=500, fetch=True)
                            saved_h = execute_values(cur, local.HSQL, h, page_size=500, fetch=True) if h else []
                            saved_c = execute_values(cur, local.CSQL, c, page_size=500, fetch=True) if c else []
                            if len(saved_h) != len(h) or len(saved_c) != len(c):
                                raise ValueError("concurrent_or_unexpected_insert_conflict")
                            local.verify_check(cur, "brsapi_historical_daily", code, [x[1] for x in saved_h], ticker)
                            local.verify_check(cur, "brsapi_candlesticks", code, [x[1] for x in saved_c], ticker, "2")
                            tally.update(archive_added=len(archive), history_inserted=len(saved_h), raw_chart_inserted=len(saved_c))

                except (ValueError, psycopg2.Error) as ex:
                    if isinstance(ex, psycopg2.Error) and ex.pgcode not in ("57014", "55P03", "23505", "23503", "23514"):
                        raise
                    with db:
                        db.execute("INSERT OR REPLACE INTO held VALUES (?,?)",(code,datetime.now(UTC).isoformat()))
                    event("withheld", ins_code=code, symbol=ticker, reason=type(ex).__name__,
                          code=getattr(ex,"pgcode",None))
                    continue
                if args.apply:
                    with db:
                        db.execute("INSERT INTO progress VALUES (?,?,?)",(code,stamp.date().isoformat(),digest))
                total.update(tally)
                event("verified", ins_code=code, symbol=ticker, company=ident[5], isin=ident[1], counts=dict(tally))
            event("finished_batch", counts=dict(total))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        event("stopped", reason=str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__,
              sqlstate=getattr(exc,"pgcode",None))
        raise SystemExit(2)

