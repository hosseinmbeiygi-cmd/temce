"""Capture the fixed five-symbol official Codal search into an isolated archive.

The market IDs are verified from a pinned local catalog; Codal itself does not
prove ins_code. Only exact ticker and issuer matches are archived as notices.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import UTC, date, datetime
import hashlib
import json
import re
import shutil
import sqlite3
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

try:
    from . import backfill_codal_public_archive as public
except ImportError:  # direct invocation
    import backfill_codal_public_archive as public

FIVE = {
    "34144395039913458": "\u0639\u06cc\u0627\u0631",
    "24874570116421877": "\u0634\u062a\u0628\u0631\u06cc\u0632",
    "778253364357513": "\u0648\u0628\u0645\u0644\u062a",
    "35425587644337450": "\u0641\u0645\u0644\u06cc",
    "8175784894140974": "\u0641\u0632\u0631",
}
ARCHIVE = "fixed_five_symbol_search.sqlite"
MAX_REQUESTS = 5


def canonical(value):
    value = unicodedata.normalize("NFC", value)
    value = value.translate(str.maketrans("\u064a\u0643\u200c", "\u06cc\u06a9 "))
    return re.sub(r"\s+", " ", value).strip()


def identities(verified):
    result = []
    for code, ticker in FIVE.items():
        row = verified.get(code)
        if (not row or row[0] != code or canonical(row[2]) != ticker
                or not canonical(row[5])):
            raise ValueError("Fixed symbol does not match the verified market catalog")
        result.append((code, ticker, canonical(row[5])))
    return result


def load_verified():
    # Existing loader validates the pinned hash without connecting to any DB.
    try:
        from .backfill_official_daily_gaps_20261208 import load_identities
    except ImportError:
        from backfill_official_daily_gaps_20261208 import load_identities
    return identities(load_identities()[0])


def fetch(start, end, page, *, ticker):
    if ticker not in FIVE.values():
        raise ValueError("Out-of-scope ticker")
    if shutil.disk_usage(public.OUT).free < public.FLOOR:
        raise public.StopArchive("Local disk safety reserve of 18 GiB reached")
    params = {
        "search": "true", "PageNumber": page, "Symbol": ticker,
        "FromDate": public.jalali(start), "ToDate": public.jalali(end),
        "Audited": "true", "NotAudited": "true", "Consolidatable": "true",
        "NotConsolidatable": "true", "Childs": "true", "Mains": "true", "Publisher": "false",
    }
    req = urllib.request.Request(public.SEARCH + "?" + urllib.parse.urlencode(params), headers={
        "User-Agent": "Mozilla/5.0", "Accept": "application/json", "Referer": "https://codal.ir/",
    })
    time.sleep(public.MIN_SPACING)
    try:
        with urllib.request.build_opener(public.PublicOnly()).open(req, timeout=16) as res:
            if "json" not in res.headers.get("Content-Type", "").lower():
                raise public.StopArchive("Unexpected non-JSON response")
            body = res.read(public.BODY_LIMIT + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise public.RateLimited(exc.headers.get("Retry-After") if exc.headers else None) from exc
        if exc.code in (401, 403):
            raise public.StopArchive(f"Official host returned HTTP {exc.code}") from exc
        raise
    if len(body) > public.BODY_LIMIT:
        raise public.StopArchive("Unexpected oversized response")
    return body


def connect(path):
    db = sqlite3.connect(path, timeout=8)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS scope(
      d1 TEXT, d2 TEXT, code TEXT, ticker TEXT NOT NULL, issuer TEXT NOT NULL,
      next_page INTEGER NOT NULL DEFAULT 1, total INTEGER, pages INTEGER,
      done INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(d1,d2,code));
    CREATE TABLE IF NOT EXISTS captured_pages(
      d1 TEXT,d2 TEXT,code TEXT,page INTEGER,sha256 TEXT,
      matched INTEGER,held INTEGER, PRIMARY KEY(d1,d2,code,page));
    CREATE TABLE IF NOT EXISTS seen_traces(
      d1 TEXT,d2 TEXT,code TEXT,trace_digest TEXT,PRIMARY KEY(d1,d2,code,trace_digest));
    CREATE TABLE IF NOT EXISTS notices(
      d1 TEXT,d2 TEXT,code TEXT,trace INTEGER, ticker TEXT, issuer TEXT,
      published TEXT, raw_json TEXT, PRIMARY KEY(d1,d2,code,trace));
    """)
    return db


def next_row(db, start, end):
    return db.execute("""SELECT code,ticker,issuer,next_page,total,pages
      FROM scope WHERE d1=? AND d2=? AND NOT done
      ORDER BY next_page, rowid LIMIT 1""", (str(start), str(end))).fetchone()


def ingest(db, start, end, state, body):
    code, ticker, issuer, page, old_total, old_pages = state
    total, pages, rows = public.decode(body, start, end)
    expected = max(0, min(public.PAGE_SIZE, total - (page - 1) * public.PAGE_SIZE))
    if (page > max(1, pages) or len(rows) != expected
            or (old_total is not None and (total, pages) != (old_total, old_pages))):
        raise ValueError("Inconsistent Codal pagination; no page accepted")
    keys = (str(start), str(end), code)
    matched = [row for row in rows if canonical(row[1]) == ticker and canonical(row[2]) == issuer]
    with db:
        # Unique trace constraint also detects duplicates anywhere in this scope;
        # all operations, including the frontier, roll back together.
        db.executemany("INSERT INTO seen_traces VALUES (?,?,?,?)",
                       ((*keys, hashlib.sha256(str(row[0]).encode('ascii')).hexdigest()) for row in rows))
        db.executemany("INSERT INTO notices VALUES (?,?,?,?,?,?,?,?)",
                       ((*keys, row[0], ticker, issuer, row[4], row[9]) for row in matched))
        db.execute("INSERT INTO captured_pages VALUES (?,?,?,?,?,?,?)",
                   (*keys, page, hashlib.sha256(body).hexdigest(), len(matched), len(rows)-len(matched)))
        db.execute("""UPDATE scope SET next_page=?,total=?,pages=?,done=?
                       WHERE d1=? AND d2=? AND code=?""",
                   (page+1, total, pages, page >= max(1, pages), *keys))
    return len(matched), len(rows)-len(matched)


def run(archive, shared, start, end, scope, *, budget=MAX_REQUESTS, fetch_page=fetch):
    for field in ("retry_not_before", "manual_review"):
        row = shared.execute("SELECT value FROM crawl_control WHERE key=?", (field,)).fetchone()
        if row and (field == "manual_review" or datetime.now(UTC) < datetime.fromisoformat(row[0])):
            raise public.StopArchive("Shared Codal archive is on hold: " + field)
    with archive:
        archive.executemany("INSERT OR IGNORE INTO scope (d1,d2,code,ticker,issuer) VALUES (?,?,?,?,?)",
                            ((str(start), str(end), *ident) for ident in scope))
    stored = archive.execute(
        "SELECT code,ticker,issuer FROM scope WHERE d1=? AND d2=?", (str(start), str(end))
    ).fetchall()
    if set(stored) != set(scope):
        raise public.StopArchive("Stored scope identity differs from verified catalog")

    ticker = None
    def checked_fetch(d1, d2, page):
        body = fetch_page(d1, d2, page, ticker=ticker)
        # Decode inside the shared guard so a challenge sets the shared hold.
        try:
            public.decode(body, d1, d2)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
            raise public.StopArchive("Unexpected official response; manual review required") from exc
        return body
    limited = public.guarded_fetch(shared, fetch_page=checked_fetch, budget=budget)
    while state := next_row(archive, start, end):
        _, ticker, _, page, _, _ = state
        body = limited(start, end, page)
        try:
            matched, held = ingest(archive, start, end, state, body)
        except (ValueError, sqlite3.IntegrityError) as exc:
            with shared:
                shared.execute("INSERT OR REPLACE INTO crawl_control VALUES (?,?)",
                               ("manual_review", datetime.now(UTC).isoformat()))
            raise public.StopArchive("Inconsistent focused pagination; manual review required") from exc
        public.log("focused_page_verified", ticker=ticker, page=page, matched=matched, held=held)
    summary = archive.execute("""SELECT s.ticker, s.total, SUM(p.matched), SUM(p.held)
      FROM scope s JOIN captured_pages p USING(d1,d2,code)
      WHERE s.d1=? AND s.d2=? GROUP BY s.code""", (str(start), str(end))).fetchall()
    public.log("focused_search_sampled", results=summary, instrument_match="ticker_and_issuer_only")


def valid_range(start, end, today):
    try:
        oldest = end.replace(year=end.year-3)
    except ValueError:
        oldest = end.replace(year=end.year-3, day=28)
    return oldest <= start <= end <= today


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--max-requests", type=int, choices=range(1, MAX_REQUESTS+1), default=MAX_REQUESTS)
    args = parser.parse_args()
    if not valid_range(args.start, args.end, datetime.now(ZoneInfo("Asia/Tehran")).date()):
        parser.error("Use an inclusive date range of at most three years ending no later than today.")
    scope = load_verified()
    public.OUT.mkdir(parents=True, exist_ok=True)
    import msvcrt
    with (public.OUT/"archive.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise public.StopArchive("An archive worker is already running") from exc
        if shutil.disk_usage(public.OUT).free < public.FLOOR:
            raise public.StopArchive("Local disk safety reserve of 18 GiB reached")
        with closing(public.connect(public.OUT/"archive.sqlite")) as shared:
            public.honor_prior_429(shared)
            with closing(connect(public.OUT/ARCHIVE)) as archive:
                run(archive, shared, args.start, args.end, scope, budget=args.max_requests)


if __name__ == "__main__":
    try:
        main()
    except public.RequestBudget as exc:
        public.log("paused", reason=str(exc))
    except public.StopArchive as exc:
        public.log("stopped", reason=str(exc))
        raise SystemExit(2)
