"""Audit one Tehran trading day's BRSAPI snapshots against public TSETMC."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

_ROOT = Path(__file__).resolve().parents[1]
# Iran observes UTC+03:30 year-round since 2023. Reject older dates rather than
# applying this boundary to historical daylight-saving days.
_TEHRAN = timezone(timedelta(hours=3, minutes=30))
_URL = "https://cdn.tsetmc.com/api/ClosingPrice/GetInstrmentsHistoryInDay/"
_FIELDS = {
    "price_first": "priceFirst",
    "price_max": "priceMax",
    "price_min": "priceMin",
    "price_close": "pClosing",
    "price_last": "pDrCotVal",
    "trade_volume": "qTotTran5J",
    "trade_count": "zTotTran",
    "price_yesterday": "priceYesterday",
    "trade_value": "qTotCap",
}
_SQL = """
SELECT id, ins_id, symbol, fetched_at, price_first, price_max, price_min,
       price_close, price_last, trade_volume, trade_count, price_yesterday, trade_value
FROM public.brsapi_symbol_snapshots
WHERE fetched_at >= $1::timestamptz AND fetched_at < $2::timestamptz
ORDER BY fetched_at DESC, id DESC
"""


def _number(value):
    try:
        if isinstance(value, bool):
            return None
        number = Decimal(str(value))
        return number if number.is_finite() else None
    except (TypeError, ValueError, InvalidOperation):
        return None


def _ins_id(value):
    key = str(value).strip()
    return key if re.fullmatch(r"[1-9][0-9]*", key) else None


def _day_bounds(day):
    if day < date(2023, 1, 1):
        raise ValueError("the Tehran boundary is supported from 2023 onward")
    return datetime.combine(day, time.min, _TEHRAN), datetime.combine(day + timedelta(days=1), time.min, _TEHRAN)


def audit(day, rows, official, min_coverage=1.0):
    """Build a reproducible report; rows must be sorted newest first."""
    if not 0 <= min_coverage <= 1:
        raise ValueError("min_coverage must be between 0 and 1")

    ref = {}
    seen = set()
    for entry in official:
        key = _ins_id(entry.get("insCode"))
        actual_day = entry.get("dEven")
        if not key or key in seen:
            raise ValueError("TSETMC returned missing, invalid, or duplicate instrument IDs")
        if actual_day not in (None, 0, "0", int(day.strftime("%Y%m%d")), day.strftime("%Y%m%d")):
            raise ValueError("TSETMC returned a row for a different date")
        seen.add(key)
        volume = _number(entry.get("qTotTran5J"))
        if volume is None or volume < 0:
            raise ValueError("TSETMC returned invalid trade volume")
        if volume > 0:
            ref[key] = entry
    if not ref:
        raise ValueError("TSETMC returned no traded instruments; verify the session and date")

    local = {}
    invalid_ids = 0
    for row in rows:
        key = _ins_id(row.get("ins_id"))
        if key is None:
            invalid_ids += 1
        else:
            local.setdefault(key, row)

    shared = local.keys() & ref.keys()
    missing = sorted(ref.keys() - local.keys())
    local_only = sorted(local.keys() - ref.keys())
    local_only_traded = [key for key in local_only if (_number(local[key].get("trade_volume")) or 0) > 0]
    differences = []
    field_counts = Counter()
    newest = rows[0].get("fetched_at") if rows else None
    oldest = rows[-1].get("fetched_at") if rows else None
    invalid_market = []
    for key in sorted(local):
        row = local[key]
        low, high, volume = (_number(row.get(k)) for k in ("price_min", "price_max", "trade_volume"))
        if (volume is not None and volume < 0) or (low is not None and high is not None and low > high):
            invalid_market.append(key)
        if key not in shared:
            continue
        issues = {}
        for local_field, official_field in _FIELDS.items():
            value = _number(row.get(local_field))
            expected = _number(ref[key].get(official_field))
            tolerance = Decimal("0.5") if local_field == "trade_value" else Decimal(0)
            if value is None or expected is None or abs(value - expected) > tolerance:
                kind = "missing_local" if value is None else "missing_reference" if expected is None else "different"
                field_counts[(local_field, kind)] += 1
                issues[local_field] = {
                    "kind": kind, "local": str(value) if value is not None else None,
                    "reference": str(expected) if expected is not None else None,
                }
        if issues:
            differences.append({"ins_id": key, "symbol": row.get("symbol"), "fields": issues})

    coverage = len(shared) / len(ref)
    passed = coverage >= min_coverage and not (
        differences or invalid_ids or invalid_market or local_only_traded or not shared
    )
    return {
        "schema_version": 1,
        "trade_date": day.isoformat(),
        "passed": passed,
        "counts": {
            "local_snapshot_rows": len(rows),
            "local_unique_ids": len(local),
            "reference_rows": len(official),
            "official_traded_ids": len(ref),
            "overlap": len(shared),
            "matched": len(shared) - len(differences),
            "mismatched": len(differences),
            "missing_official_ids": len(missing),
            "local_only_ids": len(local_only),
            "local_only_traded": len(local_only_traded),
        },
        "coverage": {"min_required": min_coverage, "actual": coverage},
        "snapshot_fetched_at": {
            "first": oldest.isoformat() if oldest else None,
            "last": newest.isoformat() if newest else None,
        },
        "missing_official_ids": missing,
        "local_only_ids": local_only,
        "local_only_traded_ids": local_only_traded,
        "mismatches": differences,
        "field_quality": {
            "invalid_id_rows": invalid_ids,
            "invalid_price_or_volume_ids": invalid_market,
            "per_field_discrepancies": {
                field: dict(sorted((kind, n) for (name, kind), n in field_counts.items() if name == field))
                for field in _FIELDS
            },
        },
    }


def _fetch_official(day):
    url = _URL + day.strftime("%Y%m%d")
    request = Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with urlopen(request, timeout=15) as response:
        payload = response.read(16 * 1024 * 1024 + 1)
    if len(payload) > 16 * 1024 * 1024:
        raise ValueError("TSETMC response exceeded the size limit")
    parsed = json.loads(payload, parse_float=Decimal)
    data = parsed.get("closingPriceDailyHistoryWithInstDetails") if isinstance(parsed, dict) else None
    if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
        raise ValueError("TSETMC response did not contain the expected row list")
    return data, {"url": url, "sha256": hashlib.sha256(payload).hexdigest()}


def _local_dsn():
    value = os.environ.get("DATABASE_URL")
    if not value:
        for line in (_ROOT / ".env").read_text(encoding="utf-8-sig").splitlines():
            if line.startswith("DATABASE_URL="):
                value = line.split("=", 1)[1].strip().strip('"').strip("'")
                break
    if not value:
        raise ValueError("DATABASE_URL not configured")
    value = value.replace("postgresql+asyncpg://", "postgresql://", 1)
    parsed = urlsplit(value)
    if parsed.scheme not in {"postgresql", "postgres"} or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("audit requires a loopback PostgreSQL DATABASE_URL")
    return value


async def _load_rows(day):
    import asyncpg

    conn = await asyncpg.connect(
        _local_dsn(), timeout=6, command_timeout=45,
        server_settings={"default_transaction_read_only": "on", "statement_timeout": "40000"},
    )
    try:
        async with conn.transaction(readonly=True):
            return [dict(row) for row in await conn.fetch(_SQL, *_day_bounds(day))]
    finally:
        await conn.close(timeout=3)


async def _run(day, min_coverage):
    rows, (official, ref_source) = await asyncio.gather(_load_rows(day), asyncio.to_thread(_fetch_official, day))
    report = audit(day, rows, official, min_coverage)
    report["sources"] = {
        "local": {"table": "public.brsapi_symbol_snapshots", "read_only": True, "day_zone": "Asia/Tehran"},
        "official": ref_source,
    }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True, type=date.fromisoformat, help="Gregorian YYYY-MM-DD in Tehran")
    parser.add_argument("--min-coverage", type=float, default=1.0, help="required fraction of official traded IDs")
    args = parser.parse_args()
    if not 0 <= args.min_coverage <= 1:
        parser.error("--min-coverage must be between 0 and 1")
    try:
        _day_bounds(args.date)
        report = asyncio.run(_run(args.date, args.min_coverage))
    except Exception as exc:
        # External driver exceptions might carry connection details: report only
        # their type. Internal validation messages contain no credentials.
        message = str(exc) if type(exc) is ValueError and not isinstance(exc, json.JSONDecodeError) else None
        print(json.dumps({"passed": False, "operational_error": type(exc).__name__, "detail": message}))
        return 2
    print(json.dumps(report, sort_keys=True, allow_nan=False))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
