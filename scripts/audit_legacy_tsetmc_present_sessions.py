"""Offline, bounded audit for pre-existing TSETMC ticks (no fetching, no repairs).

Only exact (Gregorian market session, official string insCode) is accepted. A
legacy 'present' marker means existence only. Source summaries are never inferred
from that marker or from an uncorroborated archived trade file. The default mode
does not open a PostgreSQL connection. Run DB checks after other heavy I/O settles.

An optional retained source capture consists of YYYY-MM-DD.json (unmodified
official response) and YYYY-MM-DD.source.json (metadata with exact 'url' and
'sha256' for those response bytes). Metadata is provenance evidence supplied by
the caller, not a replacement for trusted custody/TLS at acquisition.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / "artifacts"
BACKFILL = ARTIFACTS / "tsetmc_intraday_backfill_1000_20261206"
DAILY_QUEUE = ARTIFACTS / "tsetmc_daily_gap_backfill_20261208" / "queue.sqlite"
SUMMARY_URL = "https://cdn.tsetmc.com/api/ClosingPrice/GetInstrmentsHistoryInDay/"
MAX_PAYLOAD = 35_000_000
MAX_END_TO_END_CHECKS = 25
HASH = re.compile(r"[a-f0-9]{64}")
ID = re.compile(r"[1-9][0-9]{0,39}")

_SQL = """
WITH paired AS MATERIALIZED (
  SELECT "row", "time", volume, price, canceled
  FROM public.brsapi_intraday_trades
  WHERE gregorian_date=%s AND ins_id=%s
  LIMIT %s
),
checked AS MATERIALIZED (
  SELECT *, coalesce(
    "row" > 0 AND "time" IS NOT NULL AND volume > 0 AND price > 0
      AND price::text NOT IN ('NaN','Infinity','-Infinity'), false
  ) AS valid
  FROM paired
),
active AS (
  SELECT "row", "time", volume, price, count(*) AS copies
  FROM checked
  WHERE canceled IS FALSE AND valid
  GROUP BY "row", "time", volume, price
)
SELECT
  (SELECT count(*) FROM checked),
  (SELECT count(*) FROM checked WHERE canceled IS NULL),
  (SELECT count(*) FROM checked WHERE canceled IS FALSE AND NOT valid),
  count(*), coalesce(sum(volume),0), coalesce(sum(copies-1),0)
FROM active
"""


@dataclass(frozen=True)
class Candidate:
    day: str
    ins_code: str
    symbol: str | None
    market_status: str | None
    job_status: str | None
    summary_count: int | None
    summary_volume: int | None
    raw_hash: str | None


@dataclass(frozen=True)
class Reference:
    count: int
    volume: int
    evidence: tuple[str, ...]


def _valid_key(day: str, ins_code: str):
    try:
        return date.fromisoformat(day).isoformat() == day and bool(ID.fullmatch(ins_code))
    except (ValueError, TypeError):
        return False


def _positive(total) -> bool:
    return type(total) is int and total > 0


def _extract_id(value) -> str:
    if type(value) not in (str, int) or not ID.fullmatch(str(value)):
        raise ValueError("invalid_official_inscode")
    return str(value)


def choose_candidates(ledger, start, end, checkpoint, limit):
    ledger.execute("PRAGMA query_only=ON")
    ledger.execute("PRAGMA temp_store=MEMORY")
    # Limit each independent indexed date scan before merging. Do not hold the
    # SQLite snapshot open while PostgreSQL is queried.
    query = """
    WITH official AS (
      SELECT o.d,o.i FROM official_symbols o
      WHERE o.status='present' AND o.d BETWEEN ? AND ? AND (o.d,o.i)>(?,?)
        AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.d=o.d AND j.i=o.i AND j.status='inserted')
      ORDER BY d,i LIMIT ?
    ), retained_jobs AS (
      SELECT d,i FROM jobs
      WHERE status='present' AND d BETWEEN ? AND ? AND (d,i)>(?,?)
      ORDER BY d,i LIMIT ?
    ), sample AS (
      SELECT d,i FROM official UNION SELECT d,i FROM retained_jobs
      ORDER BY d,i LIMIT ?
    )
    SELECT s.d,s.i,coalesce(nullif(o.symbol,''),j.sym),o.status,j.status,j.count,j.volume,j.message
    FROM sample s
    LEFT JOIN official_symbols o ON o.d=s.d AND o.i=s.i
    LEFT JOIN jobs j ON j.d=s.d AND j.i=s.i
    ORDER BY s.d,s.i
    """
    bounds = (start, end, *checkpoint, limit)
    deadline = time.monotonic() + 5
    ledger.set_progress_handler(lambda: time.monotonic() >= deadline, 1000)
    try:
        return [Candidate(*row) for row in ledger.execute(query, (*bounds, *bounds, limit))]
    finally:
        ledger.set_progress_handler(None, 0)


def _read_limit(path: Path, limit: int):
    with path.open("rb") as f:
        content = f.read(limit + 1)
    if len(content) > limit:
        raise ValueError("evidence_size_limit")
    return content


@lru_cache(maxsize=2)
def _load_retained_summary(directory, day):
    payload = directory / (day + ".json")
    provenance = directory / (day + ".source.json")
    if not payload.exists() and not provenance.exists():
        return None
    if not payload.is_file() or not provenance.is_file():
        raise ValueError("incomplete_official_summary_evidence")
    # Prevent a retained capture path from resolving outside its approved directory.
    if payload.resolve().parent != directory or provenance.resolve().parent != directory:
        raise ValueError("official_summary_evidence_outside_scope")
    body = _read_limit(payload, MAX_PAYLOAD)
    metadata = json.loads(_read_limit(provenance, 65536))
    digest = hashlib.sha256(body).hexdigest()
    if metadata.get("url") != SUMMARY_URL + day.replace("-", "") or metadata.get("sha256") != digest:
        raise ValueError("official_summary_identity_or_hash_mismatch")
    table = json.loads(body)["closingPriceDailyHistoryWithInstDetails"]
    if not isinstance(table, list):
        raise ValueError("invalid_official_summary_shape")
    records = {}
    for row in table:
        ins_code = _extract_id(row["insCode"])
        records[ins_code] = None if ins_code in records else row
    return records, digest


def _summary_on_disk(directory, day, ins_code):
    record = _load_retained_summary(directory, day)
    if record is None:
        return None
    records, digest = record
    row = records.get(ins_code)
    if row is None:
        raise ValueError("official_summary_instrument_missing_or_ambiguous")
    if type(row.get("dEven")) is bool or row.get("dEven") not in (0, None, int(day.replace("-", ""))):
        raise ValueError("official_summary_wrong_market_date")
    count, volume = row["zTotTran"], row["qTotTran5J"]
    if not _positive(count) or not _positive(volume):
        raise ValueError("invalid_official_summary_controls")
    return (count, volume, f"retained_official_summary_sha256:{digest}")



@dataclass(frozen=True)
class DailyCapture:
    """A locally tracked, already-decoded official per-instrument capture."""

    folder: Path
    stamp: str
    digest: str


def _daily_integer(value):
    # Keep the source's 123.0 integral encoding without converting through float.
    if not isinstance(value, (int, Decimal, str)) or isinstance(value, bool) or len(str(value)) > 64:
        raise ValueError("invalid_retained_daily_integer")
    number = Decimal(value)
    if not number.is_finite() or not 0 <= number <= 2**63 - 1 or number != number.to_integral_value():
        raise ValueError("invalid_retained_daily_integer")
    return int(number)


@lru_cache(maxsize=4)
def _read_retained_daily(capture: DailyCapture, ins_code: str):
    if not HASH.fullmatch(capture.digest):
        raise ValueError("invalid_daily_hash")
    stamp = datetime.fromisoformat(capture.stamp)
    if stamp.utcoffset() is None:
        raise ValueError("invalid_daily_collection_clock")
    collector_day = stamp.astimezone(ZoneInfo("Asia/Tehran")).date()
    file = capture.folder / f"{ins_code}.{capture.digest}.json.gz"
    if not file.is_file() or file.resolve().parent != capture.folder:
        raise ValueError("missing_retained_daily_capture")
    with gzip.open(file, "rb") as f:
        body = f.read(MAX_PAYLOAD + 1)
    if len(body) > MAX_PAYLOAD or hashlib.sha256(body).hexdigest() != capture.digest:
        raise ValueError("retained_daily_integrity_error")
    rows = json.loads(body, parse_float=Decimal)["closingPriceDaily"]
    if not isinstance(rows, list) or not rows:
        raise ValueError("invalid_retained_daily_shape")
    totals = {}
    for row in rows:
        stamp_date = _daily_integer(row["dEven"])
        if len(str(stamp_date)) != 8 or _extract_id(row["insCode"]) != ins_code:
            raise ValueError("retained_daily_identity_or_date_mismatch")
        day = datetime.strptime(str(stamp_date), "%Y%m%d").date()
        key = day.isoformat()
        if day > collector_day or key in totals:
            raise ValueError("duplicate_or_future_retained_daily_session")
        count, volume = _daily_integer(row["zTotTran"]), _daily_integer(row["qTotTran5J"])
        if bool(count) != bool(volume):
            raise ValueError("invalid_retained_daily_controls")
        # Retain a placeholder for duplicate detection, but don't use an in-progress
        # session or an untraded row to assert numerical completeness.
        totals[key] = (count, volume) if day < collector_day and count else None
    return totals


def load_daily_captures(queue_file: Path, candidates):
    folder = queue_file.resolve().parent
    if not queue_file.is_file():
        raise ValueError("retained_daily_queue_missing")
    url = queue_file.resolve().as_uri() + "?mode=ro"
    deduped = {c.ins_code for c in candidates if _valid_key(c.day, c.ins_code)}
    result = {}
    with closing(sqlite3.connect(url, uri=True, timeout=3)) as queue:
        queue.execute("PRAGMA query_only=ON")
        for code in deduped:
            # The downloader records this entry only after the complete daily
            # response passes exact code/date decoding and its hash is archived.
            row = queue.execute("SELECT stamp,digest FROM downloaded WHERE code=?", (code,)).fetchone()
            if row:
                result[code] = DailyCapture(folder, *row)
    return result

def reference(candidate: Candidate, summary_dir=None, raw_dir=None, daily_capture=None):
    if not _valid_key(candidate.day, candidate.ins_code):
        return None, "invalid_scoped_identity"
    n, v = candidate.summary_count, candidate.summary_volume
    if (n is not None or v is not None) and not (_positive(n) and _positive(v)):
        return None, "invalid_ledger_reference"
    inputs = [(n, v, "official_market_day_controls_in_backfill_jobs")] if n is not None else []
    if summary_dir:
        try:
            saved = _summary_on_disk(summary_dir, candidate.day, candidate.ins_code)
        except (ValueError, OSError, TypeError, KeyError, AttributeError):
            return None, "invalid_retained_summary"
        if saved:
            inputs.append(saved)
    if daily_capture:
        try:
            saved_daily = _read_retained_daily(daily_capture, candidate.ins_code).get(candidate.day)
        except (ValueError, ArithmeticError, OSError, TypeError, KeyError, AttributeError, EOFError):
            return None, "invalid_retained_instrument_daily"
        if saved_daily:
            inputs.append((*saved_daily, f"retained_instrument_daily_sha256:{daily_capture.digest}"))
    if not inputs:
        return None, "no_independent_official_controls"
    if len({(a, b) for a, b, _ in inputs}) != 1:
        return None, "conflicting_official_controls"
    n, v = inputs[0][:2]
    sources = [source for _, _, source in inputs]
    digest = candidate.raw_hash or ""
    if raw_dir and HASH.fullmatch(digest):
        approved = raw_dir / candidate.day
        fn = approved / f"{candidate.ins_code}.{digest[:16]}.json.gz"
        # 'message' is an optional hash; absent archives do not invalidate the
        # independent summary. A present but invalid referenced file does.
        if fn.is_file():
            try:
                if approved.resolve().parent != raw_dir or fn.resolve().parent != approved.resolve():
                    raise ValueError("unsafe_archived_raw_path")
                with gzip.open(fn, "rb") as f:
                    body = f.read(MAX_PAYLOAD + 1)
                if len(body) > MAX_PAYLOAD or hashlib.sha256(body).hexdigest() != digest:
                    raise ValueError("invalid_archived_raw")
                try:
                    from .backfill_tsetmc_intraday_gaps import prepare_ticks
                except ImportError:
                    from backfill_tsetmc_intraday_gaps import prepare_ticks
                prepare_ticks(body, candidate.ins_code, date.fromisoformat(candidate.day), n, v)
                sources.append(f"checked_archived_raw_sha256:{digest}")
            except (ValueError, OSError, TypeError, KeyError, EOFError):
                return None, "invalid_correlated_archived_raw"
    return Reference(n, v, tuple(sources)), None


def classify(ref: Reference, observation, cap: int):
    ints = tuple(map(int, observation))
    scanned, unknown, invalid, count, volume, duplicate = ints
    if any(a != b or a < 0 for a, b in zip(ints, observation, strict=True)):
        verdict = "unverified_invalid_db_aggregate"
    elif scanned >= cap + 1:
        verdict = "unverified_row_cap"
    elif unknown or invalid:
        verdict = "unverified_invalid_or_unclear_rows"
    elif (count, volume) != (ref.count, ref.volume):
        verdict = "count_or_volume_mismatch"
    elif duplicate:
        verdict = "matched_distinct_totals_but_duplicate_rows"
    else:
        verdict = "matched_exact_day_inscode_count_and_volume"
    return {
        "verdict": verdict,
        "observed_count": count,
        "observed_volume": volume,
        "active_duplicate_rows": duplicate,
        "unknown_cancel_flags": unknown,
        "invalid_active_rows": invalid,
        "scanned": scanned,
    }


def audit_one(candidate, summary_dir=None, raw_dir=None, read_observation=None, cap=150_000, daily_capture=None):
    result = {
        "kind": "instrument_day",
        "day": candidate.day,
        "insCode": candidate.ins_code,
        "symbol": candidate.symbol,
        "market_state": candidate.market_status,
        "job_state": candidate.job_status,
    }
    ref, issue = reference(candidate, summary_dir, raw_dir, daily_capture)
    if issue:
        return dict(result, verdict=issue)
    result.update(official_count=ref.count, official_volume=ref.volume, evidence=ref.evidence)
    if read_observation is None:
        return dict(result, verdict="official_controls_found_db_not_checked")
    if ref.count > cap:
        return dict(result, verdict="unverified_official_count_above_row_cap")
    return dict(result, **classify(ref, read_observation(candidate, cap), cap))


@contextmanager
def _postgres():
    import psycopg2

    conf = (ROOT / ".env").read_text(encoding="utf-8-sig").splitlines()
    raw = next((line.split("=", 1)[1] for line in conf if line.startswith("DATABASE_URL=")), "")
    dsn = raw.strip().strip('"').strip("'").replace("postgresql+asyncpg://", "postgresql://", 1)
    params = urlsplit(dsn)
    if (params.scheme != "postgresql" or params.hostname not in {"localhost", "127.0.0.1", "::1"}
        or params.port not in (5432, None) or params.path != "/my_first_db" or params.query):
        raise ValueError("postgresql_target_not_audited_loopback")
    con = psycopg2.connect(
        dsn, connect_timeout=4, application_name="temce_legacy_ticks_audit",
        options="-c default_transaction_read_only=on -c statement_timeout=4500 -c lock_timeout=300",
    )
    with closing(con):
        con.autocommit = True
        with con.cursor() as cur:
            cur.execute("SELECT current_database(),inet_server_port(),current_setting('transaction_read_only')")
            if cur.fetchone() != ("my_first_db", 5432, "on"):
                raise ValueError("postgresql_effective_target_not_read_only")

            def observe(candidate, cap):
                cur.execute(_SQL, (date.fromisoformat(candidate.day), candidate.ins_code, cap + 1))
                return cur.fetchone()

            yield observe


def _resume(stream, header):
    stream.seek(0)
    fields = []
    expected = (header["start"], "")
    for line in stream:
        if not line.endswith("\n"):
            raise ValueError("torn_audit_output_new_path_required")
        item = json.loads(line)
        if not fields:
            fields.append(1)
            if item != header:
                raise ValueError("audit_output_belongs_to_different_run_mode_or_window")
        else:
            key = item["day"], item["insCode"]
            if item.get("kind") != "instrument_day" or key <= expected or not header["start"] <= key[0] <= header["end"]:
                raise ValueError("non_monotonic_audit_output_new_path_required")
            expected = key
    if not fields:
        _record(stream, header)
    return expected


def _record(stream, entry):
    stream.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
    stream.flush()
    os.fsync(stream.fileno())


@contextmanager
def _locked_output(out):
    with out.open("a+", encoding="utf-8", newline="\n") as stream:
        if os.name == "nt":
            import msvcrt

            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Closing releases the lock; no lock or state file is needed.
        yield stream


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--end", required=True, type=date.fromisoformat)
    parser.add_argument("--output-name", required=True, help="New artifacts/legacy_ticks_audit_*.jsonl; same name resumes")
    parser.add_argument("--official-summary-dir", type=Path, help="Project artifacts subdirectory with existing captures")
    parser.add_argument("--limit", type=int, default=12, help="Maximum sessions to process in this invocation")
    parser.add_argument("--row-cap", type=int, default=150_000)
    parser.add_argument("--db-check", action="store_true", help="Opt in to bounded loopback PostgreSQL read-only probes")
    parser.add_argument("--use-retained-daily", action="store_true", help="Add locally archived exact-ID daily controls")
    args = parser.parse_args(argv)
    if not 0 <= (args.end - args.start).days <= 30:
        parser.error("audit at most 31 calendar days per artifact")
    if not 1 <= args.limit <= MAX_END_TO_END_CHECKS or not 1 <= args.row_cap <= 200_000:
        parser.error("limit must be 1..25 and row-cap must be 1..200000")
    if not re.fullmatch(r"legacy_ticks_audit_[a-zA-Z0-9_-]{1,60}\.jsonl", args.output_name):
        parser.error("use a unique legacy_ticks_audit_*.jsonl filename")
    out = ARTIFACTS / args.output_name
    folder = args.official_summary_dir.resolve() if args.official_summary_dir else None
    if (out.resolve().parent != ARTIFACTS.resolve() or
        (folder and (not folder.is_dir() or not folder.is_relative_to(ARTIFACTS.resolve())))):
        parser.error("file and retained evidence must be under project artifacts")
    header = {
        "kind": "legacy_exact_tsetmc_readonly_audit_v4",
        "start": args.start.isoformat(),
        "end": args.end.isoformat(),
        "row_cap": args.row_cap,
        "db_check": args.db_check,
        "retained_daily": args.use_retained_daily,
        "official_summary_dir": str(folder) if folder else None,
        "writes_live_db": False,
        "writes_download_ledger": False,
        "contacts_official_hosts": False,
    }
    from psycopg2 import Error as PgError

    with _locked_output(out) as stream:
        checkpoint = _resume(stream, header)
        ledger_url = (BACKFILL / "state.sqlite").resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(ledger_url, uri=True, timeout=3)) as ledger:
            samples = choose_candidates(ledger, header["start"], header["end"], checkpoint, args.limit)
        daily = load_daily_captures(DAILY_QUEUE, samples) if args.use_retained_daily and samples else {}
        done = failures = 0
        context = _postgres() if samples and args.db_check else nullcontext()
        try:
            with context as read:
                for candidate in samples:
                    try:
                        report = audit_one(
                            candidate, folder, (BACKFILL / "raw").resolve(), read,
                            args.row_cap, daily.get(candidate.ins_code),
                        )
                    except PgError as exc:
                        report = {
                            "kind": "instrument_day", "day": candidate.day, "insCode": candidate.ins_code,
                            "verdict": "unverified_db_error", "error_code": exc.pgcode,
                        }
                        failures += 1
                    else:
                        failures = 0
                    report["time_utc"] = datetime.now(UTC).isoformat()
                    _record(stream, report)
                    done += 1
                    if failures >= 2:
                        break
        except (PgError, ValueError) as exc:
            print(json.dumps({"audited": done, "stage": "postgres_not_available", "error_code": getattr(exc, "pgcode", None)}))
            return 2
    print(json.dumps({"audited": done, "bounded_slice_empty": not samples, "db_check": args.db_check}))
    return 2 if failures >= 2 else 0


if __name__ == "__main__":
    raise SystemExit(main())


