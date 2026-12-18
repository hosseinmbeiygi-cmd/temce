"""Verify or explicitly append the existing keyless TSETMC daily-history pilot.

Dry run is the default and does not connect to PostgreSQL. This script never
requests a provider, changes a legacy market table, or marks prices executable.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
from collections import Counter
from datetime import datetime, time
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

_ROOT = Path(__file__).resolve().parents[1]
_ARCHIVE = _ROOT / "artifacts" / "tsetmc_daily_history_pilot_20261206"
_CATALOG_URL = "https://service.tsetmc.com/tsev2/data/TseClient2.aspx?t=Instrument"
_SERIES_URL = "https://cdn.tsetmc.com/api/ClosingPrice/GetClosingPriceDailyList/{}/0"
_TABLE = "public.temce_tsetmc_daily_archive"
_ID = re.compile(r"[1-9][0-9]{0,18}")
_ISIN = re.compile(r"[A-Z]{2}[A-Z0-9]{10}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MAX_FILE = 16 * 1024 * 1024
_COLUMNS = (
    "ins_code", "trade_date", "isin", "symbol", "market_time",
    "price_open", "price_high", "price_low", "price_close", "price_last",
    "price_yesterday", "trade_count", "trade_volume", "trade_value",
    "source_url", "payload_sha256", "catalog_sha256", "retrieved_at",
)
CREATE_SQL = f"""
CREATE TABLE IF NOT EXISTS {_TABLE} (
    ins_code text NOT NULL CHECK (ins_code ~ '^[1-9][0-9]{{0,18}}$'),
    trade_date date NOT NULL,
    isin text NOT NULL CHECK (length(isin) = 12),
    symbol text NOT NULL CHECK (length(btrim(symbol)) > 0),
    market_time time NOT NULL,
    price_open numeric NOT NULL,
    price_high numeric NOT NULL,
    price_low numeric NOT NULL CHECK (price_low > 0),
    price_close numeric NOT NULL CHECK (price_close > 0),
    price_last numeric NOT NULL,
    price_yesterday numeric NOT NULL CHECK (price_yesterday >= 0),
    trade_count bigint NOT NULL CHECK (trade_count > 0),
    trade_volume bigint NOT NULL CHECK (trade_volume > 0),
    trade_value numeric NOT NULL CHECK (trade_value >= 0),
    source_url text NOT NULL,
    payload_sha256 text NOT NULL CHECK (payload_sha256 ~ '^[0-9a-f]{{64}}$'),
    catalog_sha256 text NOT NULL CHECK (catalog_sha256 ~ '^[0-9a-f]{{64}}$'),
    retrieved_at timestamptz NOT NULL,
    execution_status text NOT NULL DEFAULT 'unknown' CHECK (execution_status = 'unknown'),
    PRIMARY KEY (ins_code, trade_date),
    CHECK (price_low <= price_open AND price_open <= price_high),
    CHECK (price_low <= price_last AND price_last <= price_high)
)
"""
INSERT_SQL = (
    f"INSERT INTO {_TABLE} (" + ", ".join(_COLUMNS) + ") VALUES %s "
    "ON CONFLICT (ins_code, trade_date) DO NOTHING RETURNING ins_code, trade_date"
)


class ArchiveError(ValueError):
    """Validation failure whose text is safe to show in the command report."""


def _read(archive: Path, name: str, *, compressed: bool, sha256: str | None = None) -> bytes:
    path = (archive / name).resolve(strict=True)
    if path.parent != archive or not path.is_file() or path.stat().st_size > _MAX_FILE:
        raise ArchiveError("archive file escaped the archive or exceeded the size limit")
    reader = gzip.open if compressed else open
    with reader(path, "rb") as stream:
        raw = stream.read(_MAX_FILE + 1)
    if len(raw) > _MAX_FILE:
        raise ArchiveError("decoded archive exceeded the size limit")
    if compressed and (
        not isinstance(sha256, str) or not _SHA256.fullmatch(sha256)
        or hashlib.sha256(raw).hexdigest() != sha256
    ):
        raise ArchiveError(f"SHA256 mismatch or absent digest for {name}")
    return raw


def _decimal(value):
    if type(value) not in (int, Decimal) or not Decimal(value).is_finite():
        raise ArchiveError("expected finite JSON number")
    return Decimal(value)


def _integer(value):
    number = _decimal(value)
    if number != number.to_integral_value() or not 0 <= number <= 2**63 - 1:
        raise ArchiveError("expected nonnegative integral value within bigint bounds")
    return int(number)


def _date(value):
    digits = str(_integer(value))
    if len(digits) != 8:
        raise ArchiveError("expected YYYYMMDD trading date")
    try:
        return datetime.strptime(digits, "%Y%m%d").date()
    except ValueError as exc:
        raise ArchiveError("invalid trading date") from exc


def _clock(value):
    digits = f"{_integer(value):06d}"
    if len(digits) != 6 or digits == "000000":
        raise ArchiveError("missing or invalid market clock")
    try:
        return time.fromisoformat(digits[:2] + ":" + digits[2:4] + ":" + digits[4:])
    except ValueError as exc:
        raise ArchiveError("invalid market clock") from exc


def _symbol(value):
    return value.translate(str.maketrans("\u064a\u0643", "\u06cc\u06a9")).strip()


def _catalog(raw, expected_count):
    result = {}
    seen = set()
    for rec in raw.decode("utf-8-sig").split(";"):
        if not rec.strip():
            continue
        fields = rec.split(",")
        if len(fields) != 18:
            raise ArchiveError("unexpected TSETMC catalog layout")
        code, isin, symbol = fields[0].strip(), fields[1].strip(), _symbol(fields[5])
        if not _ID.fullmatch(code) or code in seen:
            raise ArchiveError("invalid or duplicate catalog identifier")
        seen.add(code)
        if _ISIN.fullmatch(isin) and symbol:
            result[code] = (isin, symbol)
    if len(seen) != expected_count:
        raise ArchiveError("catalog row count does not match the manifest")
    return result


def _prices(item):
    op, hi, lo, close, last, yesterday, value = (
        _decimal(item.get(k))
        for k in ("priceFirst", "priceMax", "priceMin", "pClosing", "pDrCotVal", "priceYesterday", "qTotCap")
    )
    if not (0 < lo <= op <= hi and lo <= last <= hi and close > 0 and yesterday >= 0 and value >= 0):
        raise ArchiveError("inconsistent official prices")
    return op, hi, lo, close, last, yesterday, value


def load_pilot(path: Path):
    """Bound and validate the on-disk bundle, then return insert tuples and a report."""
    archive = Path(path).resolve(strict=True)
    raw_manifest = _read(archive, "manifest.json", compressed=False)
    manifest = json.loads(raw_manifest)
    if (
        not isinstance(manifest, dict)
        or manifest.get("pilot_only") is not True
        or manifest.get("catalog_source") != _CATALOG_URL
    ):
        raise ArchiveError("unexpected pilot manifest or catalog source")
    retrieved = datetime.fromisoformat(manifest["retrieved_at_utc"])
    if retrieved.utcoffset() is None or retrieved.utcoffset().total_seconds() != 0:
        raise ArchiveError("manifest retrieval time must be in UTC")
    catalog_hash = manifest.get("catalog_sha256")
    catalog = _catalog(
        _read(archive, "catalog.raw.txt.gz", compressed=True, sha256=catalog_hash),
        _integer(manifest.get("catalog_unique_ids")),
    )
    series = manifest.get("series")
    if not isinstance(series, list) or not 1 <= len(series) <= 64:
        raise ArchiveError("unexpected pilot series count")

    counters = Counter()
    withheld = []
    output = []
    seen = set()
    for entry in series:
        code = entry.get("ins_code")
        if not isinstance(code, str) or not _ID.fullmatch(code) or code in seen:
            raise ArchiveError("invalid or duplicate series identifier")
        seen.add(code)
        endpoint = _SERIES_URL.format(code)
        if entry.get("source") != endpoint or entry.get("status") != "ok":
            raise ArchiveError(f"unverified manifest source for {code}")
        identity = catalog.get(code)
        declared_symbol = entry.get("symbol")
        if identity and (not isinstance(declared_symbol, str) or _symbol(declared_symbol) != identity[1]):
            raise ArchiveError(f"catalog and manifest disagree for {code}")
        digest = entry.get("sha256")
        raw = _read(archive, f"{code}.json.gz", compressed=True, sha256=digest)
        items = json.loads(raw, parse_float=Decimal).get("closingPriceDaily")
        if not isinstance(items, list) or not items or len(items) != _integer(entry.get("rows")):
            raise ArchiveError(f"row count mismatch for {code}")
        traded_days = set()
        all_days = set()
        for item in items:
            if not isinstance(item, dict) or str(item.get("insCode")) != code:
                raise ArchiveError(f"payload contains wrong instrument for {code}")
            day = _date(item.get("dEven"))
            if day in all_days or day > retrieved.date():
                raise ArchiveError(f"payload contains duplicate or future date for {code}")
            all_days.add(day)
            count, volume = _integer(item.get("zTotTran")), _integer(item.get("qTotTran5J"))
            if bool(count) != bool(volume):
                raise ArchiveError(f"official count and volume disagree for {code}")
            if not count:
                counters["untraded_rows_skipped"] += 1
                continue
            traded_days.add(day)
            reason = None
            if identity is None:
                reason = "unresolved_catalog_identity"
            else:
                try:
                    market_time = _clock(item.get("hEven"))
                    op, hi, lo, close, last, yesterday, value = _prices(item)
                except ArchiveError:
                    reason = "invalid_ohlc_or_clock"
            if reason:
                counters[reason] += 1
                withheld.append({"ins_code": code, "trade_date": day.isoformat(), "reason": reason})
                continue
            isin, symbol = identity
            output.append((
                code, day, isin, symbol, market_time, op, hi, lo, close, last, yesterday,
                count, volume, value, endpoint, digest, catalog_hash, retrieved,
            ))
        if len(traded_days) != _integer(entry.get("traded_days")):
            raise ArchiveError(f"traded row count mismatch for {code}")
        if (min(all_days), max(all_days)) != (_date(entry["first"]), _date(entry["last"])):
            raise ArchiveError(f"date bounds mismatch for {code}")
        if traded_days and (min(traded_days), max(traded_days)) != (
            _date(entry["first_traded"]), _date(entry["last_traded"])
        ):
            raise ArchiveError(f"traded date bounds mismatch for {code}")
        counters["source_rows"] += len(items)
        counters["source_traded_rows"] += len(traded_days)

    output.sort(key=lambda row: row[:2])
    if not output:
        raise ArchiveError("pilot produced no rows eligible for insertion")
    return output, {
        "target_table": _TABLE,
        "series": len(series),
        "eligible_series": len({row[0] for row in output}),
        "eligible_rows": len(output),
        "first_trade_date": min(row[1] for row in output).isoformat(),
        "last_trade_date": max(row[1] for row in output).isoformat(),
        "execution_status": "unknown",
        "manifest_sha256": hashlib.sha256(raw_manifest).hexdigest(),
        "catalog_sha256": catalog_hash,
        "counts": dict(counters),
        "withheld_traded_rows": withheld,
    }


def apply_append_only(rows):
    import psycopg2
    from psycopg2.extras import execute_values

    value = next((line.split("=", 1)[1] for line in (_ROOT / ".env").read_text(
        encoding="utf-8-sig").splitlines() if line.startswith("DATABASE_URL=")), "")
    dsn = value.strip().strip('"').strip("'").replace("postgresql+asyncpg://", "postgresql://", 1)
    target = urlsplit(dsn)
    if target.scheme not in {"postgresql", "postgres"} or target.hostname not in {
        "localhost", "127.0.0.1", "::1"
    } or target.path != "/my_first_db":
        raise ArchiveError("database is not the audited local TEMCE target")
    conn = psycopg2.connect(dsn, connect_timeout=6, application_name="temce_tsetmc_daily_pilot")
    try:
        with conn, conn.cursor() as cur:
            cur.execute("SET LOCAL lock_timeout = '2s'")
            cur.execute("SET LOCAL statement_timeout = '60s'")
            cur.execute(CREATE_SQL)
            inserted = execute_values(cur, INSERT_SQL, rows, page_size=500, fetch=True)
        return len(inserted)
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=_ARCHIVE)
    parser.add_argument("--apply", action="store_true", help="explicitly append to the local archive table")
    args = parser.parse_args()
    try:
        rows, result = load_pilot(args.archive)
        result["mode"] = "apply" if args.apply else "dry_run"
        result["database_written"] = args.apply
        if args.apply:
            result["inserted_rows"] = apply_append_only(rows)
            result["existing_rows_unchanged"] = len(rows) - result["inserted_rows"]
    except Exception as exc:
        detail = str(exc) if isinstance(exc, ArchiveError) else None
        print(json.dumps({"ok": False, "error": type(exc).__name__, "detail": detail}))
        return 2
    print(json.dumps({"ok": True, **result}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
