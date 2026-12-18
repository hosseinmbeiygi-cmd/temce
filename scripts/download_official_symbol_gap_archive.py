"""Archive missing official TSETMC trade sessions for one instrument.

This is an archive-only companion to the broader backfill workers.  It uses
the public TSETMC CDN, never BrsApi, never writes application tables, and
skips sessions already present in either the raw archive or the database.
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
import time
from pathlib import Path
from typing import Any

import requests

ROOT = Path(__file__).resolve().parents[1]
BASE_URL = "https://cdn.tsetmc.com/api/"
MAX_BYTES = 48 * 1024 * 1024
MIN_DELAY_SECONDS = 2.5
SYMBOLS = {
    "ayar": ("عیار", "34144395039913458"),
    "shtebriz": ("شتبریز", "24874570116421877"),
    "vebmellat": ("وبملت", "778253364357513"),
    "femelli": ("فملی", "35425587644337450"),
    "fazar": ("فزر", "8175784894140974"),
    "moj": ("موج", "67141987086032267"),
}


def archive_date_from_name(name: str) -> str | None:
    """Extract an ISO date from a raw archive filename."""
    prefix = name[:10]
    if len(prefix) != 10 or prefix[4] != "-" or prefix[7] != "-":
        return None
    try:
        from datetime import date

        date.fromisoformat(prefix)
    except ValueError:
        return None
    return prefix


def traded_days(payload: dict[str, Any]) -> set[str]:
    """Return official sessions with non-zero trades and volume."""
    result: set[str] = set()
    for row in payload.get("closingPriceDaily", []):
        try:
            if int(row.get("zTotTran", 0) or 0) <= 0 or int(row.get("qTotTran5J", 0) or 0) <= 0:
                continue
            raw = str(row["dEven"])
            if len(raw) != 8 or not raw.isdigit():
                continue
            result.add(f"{raw[:4]}-{raw[4:6]}-{raw[6:]}")
        except (KeyError, TypeError, ValueError):
            continue
    return result


def _request_json(session: requests.Session, path: str) -> tuple[bytes, dict[str, Any]]:
    response = session.get(
        BASE_URL + path,
        timeout=(8, 28),
        allow_redirects=False,
    )
    if response.status_code != 200:
        raise RuntimeError(f"HTTP {response.status_code}")
    raw = response.content
    if len(raw) > MAX_BYTES:
        raise RuntimeError("response exceeds safety limit")
    payload = response.json()
    if not isinstance(payload, dict):
        raise RuntimeError("unexpected response shape")
    return raw, payload


def _consolidated_days(ins_id: str) -> set[str]:
    """Use an already archived official daily series when CDN calendar is unavailable."""
    daily_root = ROOT / "artifacts" / "five_symbols_consolidated_20261209" / "tsetmc" / "daily"
    matches = sorted(daily_root.glob(f"{ins_id}.*.json.gz"))
    if not matches:
        return set()
    payload = json.loads(gzip.decompress(matches[0].read_bytes()))
    return traded_days(payload if isinstance(payload, dict) else {})


def _db_dates(ins_id: str, candidate_days: set[str]) -> set[str]:
    """Read existing dates only; DB writes are intentionally out of scope."""
    sys.path.insert(0, str(ROOT / "scripts"))
    from backfill_tsetmc_intraday_gaps import db_connect

    conn = db_connect()
    try:
        with conn.cursor() as cursor:
            cursor.execute("SET statement_timeout='8000ms'")
            # Bound the scan to the official candidate dates.  The date index
            # makes this materially cheaper than an unbounded DISTINCT scan
            # over the compressed intraday table.
            cursor.execute(
                "SELECT DISTINCT gregorian_date FROM public.brsapi_intraday_trades "
                "WHERE gregorian_date = ANY(%s::date[]) AND ins_id=%s",
                (sorted(candidate_days), ins_id),
            )
            return {str(row[0]) for row in cursor.fetchall()}
    finally:
        conn.close()


def run(slug: str, limit: int, output_root: Path) -> dict[str, int | str]:
    symbol, ins_id = SYMBOLS[slug]
    output_dir = output_root / slug
    output_dir.mkdir(parents=True, exist_ok=True)
    archive_dates = {
        value
        for path in output_dir.glob("*.raw.json")
        if path.is_file() and path.stat().st_size
        for value in [archive_date_from_name(path.name)]
        if value is not None
    }
    with requests.Session() as session:
        # The workspace may expose a stale localhost proxy; this public CDN
        # path must use a direct connection like the established backfill.
        session.trust_env = False
        session.headers.update({"Accept": "application/json", "User-Agent": "TEMCE/1.0"})
        try:
            _, calendar = _request_json(session, f"ClosingPrice/GetClosingPriceDailyList/{ins_id}/")
            calendar_days = traded_days(calendar)
        except RuntimeError as exc:
            if "HTTP 404" not in str(exc):
                raise
            calendar_days = _consolidated_days(ins_id)
        days = sorted(calendar_days, reverse=True)[:1000]
        database_dates = _db_dates(ins_id, set(days))
        pending = [day for day in days if day not in archive_dates and day not in database_dates]
        saved = skipped = failed = 0
        last_request = 0.0
        for day in pending[:limit]:
            delay = MIN_DELAY_SECONDS - (time.monotonic() - last_request)
            if delay > 0:
                time.sleep(delay)
            last_request = time.monotonic()
            try:
                raw, payload = _request_json(
                    session,
                    f"Trade/GetTradeHistory/{ins_id}/{day.replace('-', '')}/false",
                )
                trades = payload.get("tradeHistory")
                if not isinstance(trades, list) or not trades:
                    failed += 1
                    print(json.dumps({"state": "empty", "symbol": symbol, "day": day}), flush=True)
                    continue
                target = output_dir / f"{day}.tsetmc.raw.json"
                if target.exists():
                    skipped += 1
                    continue
                target.write_bytes(raw)
                saved += 1
                print(json.dumps({"state": "raw_saved", "symbol": symbol, "day": day, "rows": len(trades)}), flush=True)
            except Exception as exc:  # noqa: BLE001
                failed += 1
                print(json.dumps({"state": "failed", "symbol": symbol, "day": day, "kind": type(exc).__name__}), flush=True)
                if failed >= 3:
                    break
    result = {
        "symbol": symbol,
        "calendar_days": len(days),
        "database_days": len(database_dates),
        "archive_days_before": len(archive_dates),
        "pending_before": len(pending),
        "saved": saved,
        "skipped": skipped,
        "failed": failed,
    }
    print(json.dumps(result), flush=True)
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--symbol", choices=sorted(SYMBOLS), required=True)
    parser.add_argument("--limit", type=int, default=1000)
    parser.add_argument("--output-root", type=Path, default=ROOT / "artifacts" / "ayar_1000_gapfill" / "other_symbols_raw")
    args = parser.parse_args()
    if not 1 <= args.limit <= 1000:
        parser.error("limit must be between 1 and 1000")
    run(args.symbol, args.limit, args.output_root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
