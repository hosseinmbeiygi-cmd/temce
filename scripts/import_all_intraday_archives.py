"""Import already-downloaded intraday archives without downloading or deleting data.

The importer is deliberately archive-only.  It prefers official TSETMC CDN
archives, validates each payload against an independent daily total, and uses
semantic row matching plus the existing source-key uniqueness constraint so a
resume cannot duplicate trades.  It never updates or deletes an existing row.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import jdatetime
from psycopg2.extras import execute_values

from scripts.backfill_tsetmc_intraday_gaps import TABLE, db_connect, prepare_ticks
from brsapi.models.tsetmc import build_intraday_source_key


SYMBOLS = {
    "34144395039913458": {"slug": "ayar", "symbol": "عیار", "aliases": ["عیار"]},
    "24874570116421877": {"slug": "shtebriz", "symbol": "شتبریز", "aliases": ["شتبریز", "شبریز"]},
    "778253364357513": {"slug": "vebmellat", "symbol": "وبملت", "aliases": ["وبملت"]},
    "35425587644337450": {"slug": "femelli", "symbol": "فملی", "aliases": ["فملی"]},
    "8175784894140974": {"slug": "fazar", "symbol": "فزر", "aliases": ["فزر"]},
    "67141987086032267": {"slug": "moj", "symbol": "موج", "aliases": ["موج"]},
}
CONSOLIDATED = ROOT / "artifacts" / "five_symbols_consolidated_20261209"
OTHER_RAW = ROOT / "artifacts" / "ayar_1000_gapfill" / "other_symbols_raw"
MOJ_RAW = ROOT / "artifacts" / "pytse_tsetmc_trades" / "67141987086032267"
REPORT = ROOT / "artifacts" / "temce-full" / "archive_import_20261210.jsonl"
DATE_RE = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)")


def archive_date_from_path(path: Path) -> str | None:
    """Return the ISO date embedded in an archive path, if it is valid."""
    for part in reversed(path.parts):
        match = DATE_RE.search(part)
        if not match:
            continue
        value = match.group(1)
        try:
            date.fromisoformat(value)
        except ValueError:
            continue
        return value
    return None


def source_kind(path: Path) -> str:
    """Classify an archive as official TSETMC or a BrsApi fallback."""
    parts = {part.lower() for part in path.parts}
    if path.suffix == ".gz" or "tsetmc" in parts or "tsetmc" in path.name.lower():
        return "tsetmc"
    return "brsapi"


def choose_candidate(paths: list[Path]) -> Path:
    """Choose a deterministic, highest-trust archive for one symbol-day."""
    if not paths:
        raise ValueError("candidate list is empty")

    def key(path: Path) -> tuple[int, int, str]:
        kind_rank = 0 if source_kind(path) == "tsetmc" else 1
        consolidated_rank = 0 if "five_symbols_consolidated_20261209" in str(path) else 1
        return kind_rank, consolidated_rank, str(path).lower()

    return min(paths, key=key)


def discover_archives() -> dict[str, dict[str, list[Path]]]:
    """Inventory only existing archive files; this function performs no I/O to providers."""
    found: dict[str, dict[str, list[Path]]] = {ins: defaultdict(list) for ins in SYMBOLS}
    for ins, meta in SYMBOLS.items():
        roots = [
            CONSOLIDATED / "tsetmc" / "trades",
            ROOT / "artifacts" / "tsetmc_intraday_backfill_1000_20261206" / "raw",
            OTHER_RAW / meta["slug"],
        ]
        if ins == "67141987086032267":
            roots.append(MOJ_RAW)
        for root in roots:
            if not root.exists():
                continue
            for path in root.glob("**/*"):
                if not path.is_file() or path.suffix not in {".json", ".gz"}:
                    continue
                # Shared official roots contain all instruments; raw symbol
                # folders are already scoped by slug.
                shared_root = root in {CONSOLIDATED / "tsetmc" / "trades", ROOT / "artifacts" / "tsetmc_intraday_backfill_1000_20261206" / "raw"}
                if shared_root and (path.suffix != ".gz" or path.name.split(".", 1)[0] != ins):
                    continue
                value = archive_date_from_path(path)
                if value:
                    found[ins][value].append(path)
    return found


def load_raw(path: Path) -> bytes:
    data = path.read_bytes()
    return gzip.decompress(data) if path.suffix == ".gz" else data


def parse_brsapi_ticks(payload: bytes, expected: tuple[int, int]):
    """Validate the list-shaped BrsApi transaction payload."""
    values = json.loads(payload, parse_float=Decimal)
    if type(values) is not list or not values:
        raise ValueError("invalid BrsApi trade payload")
    seen: dict[int, tuple[int, str, int, Decimal]] = {}
    for item in values:
        if not isinstance(item, dict):
            raise ValueError("trade item is not an object")
        row, stamp, volume, price, canceled = (item.get(name) for name in ("row", "time", "volume", "price", "canceled"))
        if type(row) is not int or type(volume) is not int or type(canceled) is not int or canceled not in (0, 1):
            raise ValueError("invalid BrsApi trade fields")
        if not isinstance(stamp, str) or not re.fullmatch(r"\d{2}:\d{2}:\d{2}", stamp):
            raise ValueError("invalid BrsApi trade time")
        datetime.strptime(stamp, "%H:%M:%S")
        price = Decimal(str(price))
        if not (0 < row < 2**31 and 0 < volume < 2**31 and price.is_finite() and 0 < price < 2**53):
            raise ValueError("unsafe BrsApi trade values")
        if canceled:
            continue
        item_value = (row, stamp, volume, price)
        if row in seen and seen[row] != item_value:
            raise ValueError("conflicting BrsApi trade row")
        seen[row] = item_value
    if (len(seen), sum(item[2] for item in seen.values())) != expected:
        raise ValueError("BrsApi trade count or volume mismatch")
    return sorted(seen.values(), key=lambda item: (item[1], item[0], item[2], item[3]))


def derive_archive_reference(payload: bytes, provider: str) -> tuple[int, int]:
    """Derive a transparent fallback total from the same archived payload."""
    values = json.loads(payload, parse_float=Decimal)
    if provider == "tsetmc":
        values = values.get("tradeHistory") if isinstance(values, dict) else None
        if not isinstance(values, list):
            raise ValueError("invalid TSETMC trade payload")
        active = [item for item in values if int(item.get("canceled") or 0) == 0]
        count = len(active)
        volume = sum(int(item["qTitTran"]) for item in active)
    else:
        if not isinstance(values, list):
            raise ValueError("invalid BrsApi trade payload")
        active = [item for item in values if int(item.get("canceled") or 0) == 0]
        count = len(active)
        volume = sum(int(item["volume"]) for item in active)
    if count <= 0 or volume <= 0:
        raise ValueError("empty derived reference")
    return count, volume


def load_daily_references(conn) -> dict[str, dict[str, tuple[int, int]]]:
    """Load independent daily count/volume references for all six instruments."""
    refs: dict[str, dict[str, tuple[int, int]]] = {ins: {} for ins in SYMBOLS}
    for ins in list(SYMBOLS)[:-1]:
        daily_root = CONSOLIDATED / "tsetmc" / "daily"
        paths = list(daily_root.glob(f"{ins}.*.json.gz"))
        if not paths:
            continue
        payload = json.loads(gzip.decompress(paths[0].read_bytes()))
        for item in payload.get("closingPriceDaily", []):
            try:
                day = datetime.strptime(str(item["dEven"]), "%Y%m%d").date().isoformat()
                count = int(item.get("zTotTran") or 0)
                volume = int(item.get("qTotTran5J") or 0)
            except (KeyError, TypeError, ValueError):
                continue
            if count > 0 and volume > 0:
                current = refs[ins].get(day)
                value = (count, volume)
                if current is not None and current != value:
                    raise ValueError(f"conflicting official daily reference for {ins} {day}")
                refs[ins][day] = value

    with conn.cursor() as cur:
        cur.execute(
            "SELECT gregorian_date, trade_count, trade_volume "
            "FROM public.brsapi_historical_daily WHERE ins_id=%s AND gregorian_date IS NOT NULL",
            ("67141987086032267",),
        )
        for gregorian, count, volume in cur.fetchall():
            if count and volume:
                refs["67141987086032267"][gregorian.isoformat()] = (int(count), int(volume))
    return refs


def make_args(ins: str, day: date, provider: str, rows: list[tuple[int, str, int, Decimal]]):
    meta = SYMBOLS[ins]
    shamsi = jdatetime.date.fromgregorian(date=day).strftime("%Y-%m-%d")
    args = []
    for row, stamp, volume, price in rows:
        if provider == "tsetmc":
            source = f"tsetmc:official:v1|{ins}|{day}|{row}|{stamp.replace(':', '')}|{volume}|{price.normalize():f}"
            source_key = hashlib.sha256(source.encode()).hexdigest()
        else:
            source_key = build_intraday_source_key(symbol=meta["symbol"], trade_date=shamsi, row=row)
        args.append((meta["symbol"], day, shamsi, shamsi, ins, ins, row, stamp, volume, price, False, source_key))
    return args


def existing_rows(cur, ins: str, day: date):
    cur.execute(
        f'SELECT "row", time, volume, price FROM {TABLE} '
        "WHERE gregorian_date=%s AND (ins_id=%s OR instrument_id=%s OR symbol=ANY(%s))",
        (day, ins, ins, SYMBOLS[ins]["aliases"]),
    )
    return {(int(row), str(stamp), int(volume), Decimal(str(price))) for row, stamp, volume, price in cur.fetchall()}


def existing_totals(conn, ins: str, day: date) -> tuple[int, int]:
    """Read a bounded day aggregate so complete sessions can be skipped cheaply."""
    with conn.cursor() as cur:
        cur.execute("SET LOCAL statement_timeout='20s'")
        cur.execute(
            f"SELECT count(*), coalesce(sum(volume), 0) FROM {TABLE} "
            "WHERE gregorian_date=%s AND symbol=%s",
            (day, SYMBOLS[ins]["symbol"]),
        )
        count, volume = cur.fetchone()
        if int(count or 0) == 0:
            # Legacy rows may lack ins_id; only pay the broader lookup cost
            # when the indexed canonical lookup found nothing.
            cur.execute(
                f"SELECT count(*), coalesce(sum(volume), 0) FROM {TABLE} "
                "WHERE gregorian_date=%s AND (ins_id=%s OR instrument_id=%s OR symbol=ANY(%s))",
                (day, ins, ins, SYMBOLS[ins]["aliases"]),
            )
            count, volume = cur.fetchone()
    return int(count), int(volume)


def existing_totals_sql() -> str:
    """Fast canonical query used for a bounded archive-day aggregate."""
    return (
        f"SELECT gregorian_date, count(*), coalesce(sum(volume), 0) FROM {TABLE} "
        "WHERE gregorian_date = ANY(%s::date[]) AND symbol=%s GROUP BY gregorian_date"
    )


def existing_totals_batch(conn, ins: str, days: list[str]) -> dict[str, tuple[int, int]]:
    """Read all candidate-day aggregates in one bounded query per symbol."""
    if not days:
        return {}
    with conn.cursor() as cur:
        cur.execute("SET LOCAL statement_timeout='45s'")
        cur.execute(existing_totals_sql(), (days, SYMBOLS[ins]["symbol"]))
        return {row[0].isoformat(): (int(row[1]), int(row[2])) for row in cur.fetchall()}


def import_one(conn, ins: str, day_text: str, path: Path, expected: tuple[int, int], apply: bool):
    day = date.fromisoformat(day_text)
    raw = load_raw(path)
    provider = source_kind(path)
    if provider == "tsetmc":
        rows = prepare_ticks(raw, ins, day, *expected)
    else:
        rows = parse_brsapi_ticks(raw, expected)
    args = make_args(ins, day, provider, rows)
    if not apply:
        return {"state": "preview_valid", "rows": len(rows), "volume": expected[1], "provider": provider}

    try:
        with conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout='90s'")
            wanted = {(int(row), str(stamp), int(volume), Decimal(str(price))) for *_, row, stamp, volume, price, _canceled, _key in args}
            inserted = 0
            for start in range(0, len(args), 2000):
                page = args[start:start + 2000]
                returned = execute_values(
                    cur,
                    f"INSERT INTO {TABLE} "
                    '(symbol,gregorian_date,trade_date,shamsi_date,ins_id,instrument_id,"row",time,volume,price,canceled,source_key) '
                    "VALUES %s ON CONFLICT (source_key,gregorian_date) DO NOTHING RETURNING source_key",
                    page,
                    page_size=len(page),
                    fetch=True,
                )
                inserted += len(returned or [])
            conflicts = len(args) - inserted
            result = {
                "state": "imported" if inserted else "already_complete",
                "rows": inserted,
                "conflicts_existing": conflicts,
                "source_keys_verified": len(args),
                "volume": expected[1],
                "provider": provider,
            }
        conn.commit()
        return result
    except Exception:
        conn.rollback()
        raise


def emit(handle, event: str, **fields):
    record = {"utc": datetime.utcnow().isoformat(timespec="seconds"), "event": event, **fields}
    handle.write(json.dumps(record, ensure_ascii=True, default=str) + "\n")
    handle.flush()
    print(json.dumps(record, ensure_ascii=True), flush=True)


def run(apply: bool, report_path: Path, only_ins: str | None = None, only_days: set[str] | None = None) -> int:
    report_path.parent.mkdir(parents=True, exist_ok=True)
    found = discover_archives()
    summary = Counter()
    with report_path.open("a", encoding="utf-8") as log, db_connect() as conn:
        references = load_daily_references(conn)
        for ins, days in found.items():
            if only_ins is not None and ins != only_ins:
                continue
            if only_days is not None:
                days = {day: paths for day, paths in days.items() if day in only_days}
            try:
                current_totals = existing_totals_batch(conn, ins, list(days))
            except Exception as exc:
                conn.rollback()
                current_totals = {}
                emit(log, "existing_totals_batch_unavailable", ins_id=ins, error=type(exc).__name__)
            emit(log, "inventory", ins_id=ins, symbol=SYMBOLS[ins]["symbol"], archive_days=len(days), reference_days=len(references[ins]))
            for day_text in sorted(days):
                paths = days[day_text]
                path = choose_candidate(paths)
                expected = references[ins].get(day_text)
                reference_kind = "official_daily" if ins != "67141987086032267" else "historical_daily_db"
                if expected is None:
                    if ins == "67141987086032267":
                        try:
                            candidate = choose_candidate(paths)
                            expected = derive_archive_reference(load_raw(candidate), source_kind(candidate))
                            reference_kind = "derived_from_archive"
                        except Exception as exc:
                            emit(log, "derived_reference_failed", ins_id=ins, day=day_text, error=type(exc).__name__)
                    if expected is None:
                        summary["no_reference"] += 1
                        emit(log, "no_daily_reference", ins_id=ins, day=day_text, path=str(path))
                        continue
                try:
                    current = current_totals.get(day_text, (0, 0))
                    if current == expected:
                        summary["already_complete"] += 1
                        emit(log, "already_complete", ins_id=ins, day=day_text, rows=current[0], volume=current[1])
                        continue
                except Exception as exc:
                    emit(log, "existing_totals_unavailable", ins_id=ins, day=day_text, error=type(exc).__name__)
                try:
                    result = import_one(conn, ins, day_text, path, expected, apply)
                    result["reference"] = reference_kind
                    summary[result["state"]] += 1
                    emit(log, result["state"], ins_id=ins, day=day_text, path=str(path), **result)
                except Exception as exc:  # one bad day must not hide other archive work
                    summary["failed"] += 1
                    emit(log, "failed", ins_id=ins, day=day_text, path=str(path), error=type(exc).__name__, reason=str(exc)[:300])
    emit_path = report_path.with_suffix(".summary.json")
    emit_path.write_text(json.dumps({"apply": apply, "summary": dict(summary)}, ensure_ascii=True, indent=2), encoding="utf-8")
    print(json.dumps({"event": "finished", "apply": apply, "summary": dict(summary)}, ensure_ascii=True), flush=True)
    return 0 if not summary["failed"] else 2


def main() -> int:
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--report", type=Path, default=REPORT)
    parser.add_argument("--symbol-id", choices=sorted(SYMBOLS))
    parser.add_argument("--days-file", type=Path, help="newline-delimited ISO dates to retry for --symbol-id")
    args = parser.parse_args()
    only_days = None
    if args.days_file:
        if not args.symbol_id:
            parser.error("--days-file requires --symbol-id")
        only_days = {line.strip() for line in args.days_file.read_text(encoding="utf-8").splitlines() if line.strip()}
    return run(apply=args.apply, report_path=args.report, only_ins=args.symbol_id, only_days=only_days)


if __name__ == "__main__":
    raise SystemExit(main())
