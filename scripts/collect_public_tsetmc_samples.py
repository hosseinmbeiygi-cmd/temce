"""First-party TSETMC public CDNs: bounded raw archive, never database insertion."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
import ssl
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib import error, request

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "artifacts" / "tsetmc_public_samples_20261209"
CDN = "https://cdn.tsetmc.com/api/"
DAY = 20261206
SAMPLE = "7745894403636165"
INDEX = "32097828799138957"
MAX_BYTES = 16 * 1024 * 1024
MIN_FREE = 18 * 1024**3
# One representative response per existing source, not an all-symbol backfill.
SOURCES = (
    ("instruments_history_in_day", f"{CDN}ClosingPrice/GetInstrmentsHistoryInDay/{DAY}"),
    ("index_b2_history", f"{CDN}Index/GetIndexB2History/{INDEX}"),
    ("closing_price_info", f"{CDN}ClosingPrice/GetClosingPriceInfo/{SAMPLE}"),
    ("legacy_instrument_catalog", "https://service.tsetmc.com/tsev2/data/TseClient2.aspx?t=Instrument"),
)


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("provider_redirect")


def count_verified(source, body):
    if source == "legacy_instrument_catalog":
        rows = [r.split(",") for r in body.decode("utf-8-sig").split(";") if r.strip()]
        ids = [r[0].strip() for r in rows]
        named = sum(len(r) == 18 and bool(r[1].strip()) and bool(r[5].strip()) for r in rows)
        if named < 100 or len(set(ids)) != len(rows) or not all(
            len(r) == 18 and key.isascii() and key.isdecimal() and key[0] != "0"
            for r, key in zip(rows, ids, strict=True)
        ):
            raise ValueError("catalog_schema")
        return len(rows)
    data = json.loads(body)
    if source == "closing_price_info":
        row = data["closingPriceInfo"]
        price = float(row["pClosing"])
        if str(row["insCode"]) != SAMPLE or not int(row["dEven"]) or not math.isfinite(price) or price <= 0:
            raise ValueError("quote_identity")
        return 1
    if source == "index_b2_history":
        rows = data["indexB2"]
        marks = [str(r["dEven"]) for r in rows if 0 < float(r["xNivInuClMresIbs"]) < math.inf]
        if len(marks) < 1000 or not all(len(d) == 8 and d.isascii() and d.isdecimal() for d in marks):
            raise ValueError("index_schema")
        return len(marks)
    if source != "instruments_history_in_day":
        raise ValueError("unknown_source")
    rows = data["closingPriceDailyHistoryWithInstDetails"]
    ids = [str(r["insCode"]) for r in rows]
    if not rows or len(ids) != len(set(ids)) or not all(
        i.isascii() and i.isdecimal() and i[0] != "0" for i in ids
    ) or not all(r.get("dEven") in (DAY, str(DAY), 0, None) for r in rows):
        raise ValueError("market_day_schema")
    if not any(int(r["zTotTran"]) > 0 and int(r["qTotTran5J"]) > 0 for r in rows):
        raise ValueError("market_day_empty")
    return len(rows)


def collect(source, url, opener):
    req = request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json,text/plain"})
    with opener.open(req, timeout=12) as res:
        mime = res.headers.get_content_type()
        if res.status != 200 or res.geturl() != url:
            raise ValueError("unexpected_status_or_origin")
        if (source == "legacy_instrument_catalog" and mime not in ("text/plain", "application/octet-stream")) or (
            source != "legacy_instrument_catalog" and mime != "application/json"
        ):
            raise ValueError("unverified_content_type")
        body = res.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError("response_size")
    return body, count_verified(source, body)


def write_receipt(log, **details):
    public = {"utc": datetime.now(UTC).isoformat(), **details}
    row = json.dumps(public, ensure_ascii=True)
    log.write(row + chr(10))
    log.flush()
    print(row, flush=True)


def main():
    import msvcrt

    from temce_public_download_supervisor_20261208 import SCRIPTS, active

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-public-archive", action="store_true", required=True)
    parser.add_argument("--only", nargs="+", choices=tuple(name for name, _ in SOURCES))
    args = parser.parse_args()
    supported = dict(SOURCES)
    selected = tuple((name, supported[name]) for name in dict.fromkeys(args.only)) if args.only else SOURCES
    if shutil.disk_usage(ROOT).free <= MIN_FREE:
        return 2
    if any(active(SCRIPTS[group]) for group in ("daily", "intraday")) or active(
        ("temce_public_download_supervisor_20261208.py",)
    ):
        print("existing TSETMC worker; no request made")
        return 2
    OUT.mkdir(exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    opener = request.build_opener(NoRedirect())
    with (OUT / "batch.lock").open("a+b") as lock:
        try:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            print("public collection already active")
            return 2
        with (OUT / f"{stamp}.jsonl").open("x", encoding="utf-8") as log:
            write_receipt(log, event="started", planned=len(selected))
            for ordinal, (source, url) in enumerate(selected):
                if ordinal:
                    time.sleep(8)
                if shutil.disk_usage(ROOT).free <= MIN_FREE or any(active(SCRIPTS[g]) for g in ("daily", "intraday")):
                    write_receipt(log, source=source, event="stopped", reason="disk_or_worker_guard")
                    return 2
                try:
                    body, records = collect(source, url, opener)
                except error.HTTPError as exc:
                    write_receipt(log, source=source, event="stopped", reason="official_http", status=exc.code)
                    return 2
                except (OSError, ssl.SSLError, ValueError, KeyError, TypeError, OverflowError) as exc:
                    write_receipt(log, source=source, event="stopped", reason=type(exc).__name__)
                    return 2
                digest = hashlib.sha256(body).hexdigest()
                relative = f"{source}.{digest}.raw"
                path = OUT / relative
                try:
                    with path.open("xb") as target:
                        target.write(body)
                except FileExistsError:
                    if path.stat().st_size != len(body) or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                        write_receipt(log, source=source, event="stopped", reason="existing_hash_mismatch")
                        return 2
                    write_receipt(log, source=source, event="already_archived", file=relative, records=records, sha256=digest)
                else:
                    write_receipt(log, source=source, event="archived", bytes=len(body), records=records, file=relative, sha256=digest)
            write_receipt(log, event="finished", app_rows=0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
