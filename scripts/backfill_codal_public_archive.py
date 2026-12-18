"""Bounded resumable archive of the public Codal search results, all issuers."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import shutil
import socket
import sqlite3
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path

import jdatetime

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "artifacts" / "codal_public_archive"
SEARCH = "https://search.codal.ir/api/search/v2/q"
FLOOR = 18 * 1024**3
PAGE_SIZE = 20
MAX_PAGES = 35
MIN_SPACING = 15
MAX_REQUESTS = 10
DEFAULT_COOLDOWN = timedelta(hours=24)
BODY_LIMIT = 3_000_000


class StopArchive(RuntimeError):
    """Stop instead of working around source controls or storage limits."""


class OfficialChallenge(StopArchive):
    pass


class RequestBudget(StopArchive):
    pass


class RateLimited(StopArchive):
    def __init__(self, retry_after=None):
        super().__init__("Official host returned HTTP 429; no further requests")
        self.retry_after = retry_after


def cooldown_until(value, now):
    try:
        target = now + timedelta(seconds=int(value)) if str(value).isdigit() else parsedate_to_datetime(value)
        if target.tzinfo is None:
            target = target.replace(tzinfo=UTC)
    except (OverflowError, TypeError, ValueError):
        target = now
    return max(now + DEFAULT_COOLDOWN, target)


def source_failure_code(error):
    """Stable safe diagnostics: never include a URL, headers, or an exception message."""
    if isinstance(error, urllib.error.HTTPError):
        return f"http_{error.code}"
    reason = error.reason if isinstance(error, urllib.error.URLError) else error
    if isinstance(reason, ssl.SSLCertVerificationError):
        return "tls_certificate"
    if isinstance(reason, ssl.SSLError):
        return "tls_handshake"
    if isinstance(reason, socket.gaierror):
        return "dns_resolution"
    if isinstance(reason, TimeoutError):
        return "timeout"
    if isinstance(reason, ConnectionError):
        return "connection"
    return "transport_unknown"


def guarded_fetch(db, *, fetch_page=None, budget=MAX_REQUESTS, now=None):
    if not 1 <= budget <= MAX_REQUESTS:
        raise ValueError(f"Codal request budget must be 1..{MAX_REQUESTS}")
    if fetch_page is None:
        fetch_page = fetch
    if now is None:
        def now():
            return datetime.now(UTC)
    remaining = budget

    def wrapped(start, end, page):
        nonlocal remaining
        row = db.execute("SELECT value FROM crawl_control WHERE key='retry_not_before'").fetchone()
        if row and now() < datetime.fromisoformat(row[0]):
            raise StopArchive("Codal cooldown until " + row[0])
        if db.execute("SELECT 1 FROM crawl_control WHERE key='manual_review'").fetchone():
            raise StopArchive("Codal access or response requires manual review")
        if remaining <= 0:
            raise RequestBudget("Request budget reached; saved pages retained")
        remaining -= 1
        try:
            return fetch_page(start, end, page)
        except RateLimited as exc:
            with db:
                db.execute("INSERT OR REPLACE INTO crawl_control VALUES (?,?)",
                           ("retry_not_before", cooldown_until(exc.retry_after, now()).isoformat()))
            raise
        except StopArchive as exc:
            if "disk safety reserve" not in str(exc):
                with db:
                    db.execute("INSERT OR REPLACE INTO crawl_control VALUES (?,?)",
                               ("manual_review", now().isoformat()))
            raise
        except OSError as exc:
            with db:
                db.execute("INSERT OR REPLACE INTO crawl_control VALUES (?,?)",
                           ("retry_not_before", (now() + timedelta(minutes=15)).isoformat()))
            raise StopArchive(f"Codal network error ({source_failure_code(exc)}); no rapid retry") from exc
    return wrapped


def log(event, **details):
    print(json.dumps({"utc": datetime.now(UTC).isoformat(), "event": event, **details},
                     ensure_ascii=True), flush=True)


class PublicOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise StopArchive("Unexpected redirect; no alternate endpoint or auth attempted")


def jalali(d):
    return jdatetime.date.fromgregorian(date=d).strftime("%Y/%m/%d")


def fetch(start, end, page):
    if shutil.disk_usage(ROOT).free < FLOOR:
        raise StopArchive("Local disk safety reserve of 18 GiB reached")
    params = {
        "search": "true", "PageNumber": page, "FromDate": jalali(start), "ToDate": jalali(end),
        "Audited": "true", "NotAudited": "true", "Consolidatable": "true",
        "NotConsolidatable": "true", "Childs": "true", "Mains": "true", "Publisher": "false",
    }
    req = urllib.request.Request(SEARCH + "?" + urllib.parse.urlencode(params), headers={
        "User-Agent": "Mozilla/5.0", "Accept": "application/json", "Referer": "https://codal.ir/",
    })
    time.sleep(MIN_SPACING)
    try:
        with urllib.request.build_opener(PublicOnly()).open(req, timeout=16) as res:
            if "json" not in res.headers.get("Content-Type","").lower():
                raise StopArchive("Unexpected non-JSON response; no fallback or challenge solving")
            body = res.read(BODY_LIMIT + 1)
    except urllib.error.HTTPError as error:
        if error.code == 429:
            raise RateLimited(error.headers.get("Retry-After") if error.headers else None) from error
        if error.code in (401, 403):
            raise StopArchive(f"Official host returned HTTP {error.code}; no further requests") from error
        raise
    if len(body) > BODY_LIMIT:
        raise StopArchive("Unexpected oversized page")
    return body


_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def decode(body, start, end):
    obj = json.loads(body)
    if obj.get("IsAttacker") is not False:
        raise OfficialChallenge("Official response reported a challenge or unknown state; no further requests")
    total, pages, letters = obj.get("Total"), obj.get("Page"), obj.get("Letters")
    if type(total) is not int or type(pages) is not int or min(total, pages) < 0 or not isinstance(letters, list):
        raise ValueError("Unexpected pagination shape")
    if total > 0 and pages != (total + PAGE_SIZE - 1) // PAGE_SIZE:
        raise ValueError("Reported page count is inconsistent with reported total")
    if total == 0 and (letters or pages not in (0,1)):
        raise ValueError("Inconsistent empty window")
    out = []
    for row in letters:
        tracing = row.get("TracingNo")
        if type(tracing) is not int or tracing <= 0:
            raise ValueError("Missing canonical tracing number")
        published = str(row.get("PublishDateTime","")).strip().translate(_DIGITS)
        token = published.split()[0].split("/") if published else []
        if len(token) != 3:
            raise ValueError("Missing canonical publication date")
        when = jdatetime.date(*map(int,token)).togregorian()
        if not start <= when <= end:
            raise ValueError("Official publication date outside window")
        out.append((tracing, str(row.get("Symbol") or ""), str(row.get("CompanyName") or ""),
                    str(row.get("Title") or ""), when.isoformat(),
                    str(row.get("Url") or ""), str(row.get("AttachmentUrl") or ""),
                    str(row.get("PdfUrl") or ""), str(row.get("ExcelUrl") or ""),
                    json.dumps(row,ensure_ascii=False,separators=(",",":"))))
    return total, pages, out


def archive_page(db, start, end, page, body):
    digest = hashlib.sha256(body).hexdigest()
    with db:
        db.execute("INSERT OR IGNORE INTO raw_pages VALUES (?,?,?,?,?)",
                   (str(start), str(end), page, digest, gzip.compress(body,mtime=0)))


def cached_page(db, start, end, page):
    """Reuse only a single unambiguous, integrity-verified archived page."""
    variants = db.execute(
        "SELECT sha256,body_gzip FROM raw_pages WHERE d1=? AND d2=? AND page=? LIMIT 3",
        (str(start), str(end), page),
    ).fetchall()
    decoded = []
    if len(variants) >= 3:
        return None
    for signature, zipped in variants:
        try:
            body = gzip.decompress(zipped)
            if len(body) > BODY_LIMIT or hashlib.sha256(body).hexdigest() != signature:
                return None
            decoded.append(decode(body, start, end))
        except (OSError, EOFError, ValueError, TypeError, KeyError, StopArchive):
            return None
    return decoded[0] if decoded and all(v == decoded[0] for v in decoded) else None


def scan_window(db, start, end, *, fetch_page=fetch, max_pages=MAX_PAGES, resume=False):
    if db.execute("SELECT 1 FROM windows WHERE d1=? AND d2=?", (str(start),str(end))).fetchone():
        return
    def fresh(page):
        body = fetch_page(start,end,page)
        archive_page(db,start,end,page,body)
        return decode(body,start,end)

    previous_first = cached_page(db,start,end,1) if resume else None
    # An already-observed split covers the same dates even if totals changed later.
    if previous_first and previous_first[1] > max_pages and start < end:
        total, pages, first = previous_first
    else:
        total, pages, first = fresh(1)
    if pages > max_pages and start < end:
        mid = start + (end-start)//2
        scan_window(db, mid+timedelta(days=1), end, fetch_page=fetch_page, max_pages=max_pages, resume=resume)
        scan_window(db, start, mid, fetch_page=fetch_page, max_pages=max_pages, resume=resume)
        return
    if pages > max_pages:
        raise ValueError("Single day exceeds configured page limit; reconcile separately")
    rows = {r[0]:r for r in first}
    if len(rows) != len(first) or len(first) != min(total,PAGE_SIZE):
        raise ValueError("Duplicate or incomplete first page")
    candidates = {}
    if previous_first == (total,pages,first):
        for number in range(2, pages+1):
            cached = cached_page(db,start,end,number)
            if cached is None or cached[:2] != (total,pages):
                break
            candidates[number] = cached
    checked = {}
    if candidates:
        edge = max(candidates)
        checked[edge] = fresh(edge)
        if checked[edge] != candidates[edge]:
            candidates.clear()
    for p in range(2,pages+1):
        t, n, current = checked.get(p) or candidates.get(p) or fresh(p)
        if t != total or n != pages or len(current) != min(PAGE_SIZE, total-(p-1)*PAGE_SIZE):
            raise ValueError("Window changed mid-scan; retain raw and retry later")
        for r in current:
            if r[0] in rows:
                raise ValueError("Repeated tracing number across pages; not marked complete")
            rows[r[0]] = r
    if len(rows) != total:
        raise ValueError("Unique tracing count does not equal official total")
    with db:
        before = db.total_changes
        db.executemany("INSERT OR IGNORE INTO disclosures VALUES (?,?,?,?,?,?,?,?,?,?)",rows.values())
        new = db.total_changes-before
        db.execute("INSERT INTO windows VALUES (?,?,?,?)",(str(start),str(end),total,pages))
    log("window_verified",start=str(start),end=str(end),official_count=total,pages=pages,inserted=new)


def connect(path):
    db = sqlite3.connect(path,timeout=8)
    db.executescript("""
      CREATE TABLE IF NOT EXISTS disclosures(tracing_no INTEGER PRIMARY KEY,symbol TEXT NOT NULL,issuer TEXT NOT NULL,
       title TEXT NOT NULL,published_gregorian TEXT NOT NULL,report_link TEXT NOT NULL,attachment_link TEXT NOT NULL,
       pdf_link TEXT NOT NULL,excel_link TEXT NOT NULL,raw_json TEXT NOT NULL);
      CREATE INDEX IF NOT EXISTS ix_disclosures_symbol_date ON disclosures(symbol,published_gregorian);
      CREATE TABLE IF NOT EXISTS raw_pages(d1 TEXT,d2 TEXT,page INTEGER,sha256 TEXT,body_gzip BLOB,
       PRIMARY KEY(d1,d2,page,sha256));
      CREATE TABLE IF NOT EXISTS windows(d1 TEXT,d2 TEXT,total INTEGER,pages INTEGER,PRIMARY KEY(d1,d2));
      CREATE TABLE IF NOT EXISTS crawl_control(key TEXT PRIMARY KEY,value TEXT NOT NULL);
    """)
    return db


def honor_prior_429(db):
    """Seed the first cooldown from pre-upgrade local logs, without a new request."""
    if db.execute("SELECT 1 FROM crawl_control WHERE key IN ('retry_not_before','legacy_checked')").fetchone():
        return
    stops = []
    for path in OUT.glob("codal_*.stdout.jsonl"):
        with path.open("rb") as f:
            size = f.seek(0,2)
            f.seek(max(0,size-8192))
            for line in f.read(8192).splitlines():
                try:
                    event = json.loads(line)
                    if event.get("event") == "stopped" and "HTTP 429" in event.get("reason",""):
                        stops.append(datetime.fromisoformat(event["utc"]))
                except (ValueError, AttributeError, KeyError, TypeError):
                    continue
    with db:
        if stops:
            db.execute("INSERT INTO crawl_control VALUES (?,?)",
                       ("retry_not_before", (max(stops)+DEFAULT_COOLDOWN).isoformat()))
        db.execute("INSERT INTO crawl_control VALUES ('legacy_checked','yes')")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--start",type=date.fromisoformat,default=jdatetime.date(1382,1,1).togregorian())
    parser.add_argument("--end",type=date.fromisoformat,default=date(2026,12,6))
    parser.add_argument("--max-requests", type=int, choices=range(1, MAX_REQUESTS + 1), default=MAX_REQUESTS)
    args = parser.parse_args()
    if args.start>args.end:
        parser.error("start must be on or before end")
    OUT.mkdir(parents=True,exist_ok=True)
    import msvcrt
    with (OUT/"archive.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError as exc:
            raise StopArchive("An archive worker is already running") from exc
        with connect(OUT/"archive.sqlite") as db:
            honor_prior_429(db)
            limited_fetch = guarded_fetch(db, budget=args.max_requests)
            log("started",start=str(args.start),end=str(args.end),scope="all public issuers")
            end=args.end
            errors=0
            while end>=args.start:
                start=max(args.start,end-timedelta(days=27))
                try:
                    scan_window(db,start,end,fetch_page=limited_fetch,resume=True)
                except OfficialChallenge:
                    with db:
                        db.execute("INSERT OR REPLACE INTO crawl_control VALUES (?,?)",
                                   ("manual_review", datetime.now(UTC).isoformat()))
                    raise
                except (ValueError,TypeError,KeyError,OSError) as exc:
                    errors+=1
                    log("unverified_window",start=str(start),end=str(end),kind=type(exc).__name__,reason=str(exc))
                    if errors>=3:
                        raise StopArchive("Three unreconciled windows; investigate before continuing")
                end=start-timedelta(days=1)
            n=db.execute("SELECT count(*) FROM disclosures").fetchone()[0]
            log("finished" if not errors else "finished_with_gaps", notices=n, unverified_windows=errors)


if __name__ == "__main__":
    try:
        main()
    except RequestBudget as exc:
        log("paused",reason=str(exc))
    except StopArchive as exc:
        log("stopped",reason=str(exc))
        raise SystemExit(2)
