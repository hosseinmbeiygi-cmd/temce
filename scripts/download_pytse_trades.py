"""Archive missing TSETMC trading sessions using pytse-client 1.0.0."""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import re
import shutil
import time
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

import jdatetime
import requests
from backfill_tsetmc_intraday_gaps import FLOOR, OUT, ROOT, db_connect

MAX_BYTES = 48 * 1024 * 1024
SYMBOLS = {"moj": ("\u0645\u0648\u062c", "67141987086032267", "IRT3MOJF0001")}
ROOT_ARCHIVE = ROOT / "artifacts"


def emit(state, **fields):
    print(json.dumps({"state": state, **fields}, ensure_ascii=True), flush=True)


def request_json(session, url, last):
    u = urlsplit(url)
    if (u.scheme, u.netloc) != ("https", "cdn.tsetmc.com") or not u.path.startswith("/api/"):
        raise ValueError("unexpected public source URL")
    time.sleep(max(0, 5.1 - (time.monotonic() - last[0])))
    last[0] = time.monotonic()
    with session.get(url, timeout=(8, 25), stream=True, allow_redirects=False) as response:
        emit("response", status=response.status_code, route=u.path)
        if response.status_code != 200:
            raise requests.HTTPError(f"HTTP {response.status_code}", response=response)
        chunks = bytearray()
        for chunk in response.iter_content(65536):
            chunks.extend(chunk)
            if len(chunks) > MAX_BYTES or time.monotonic() - last[0] > 75:
                raise ValueError("response size or time limit exceeded")
        raw = bytes(chunks)
        return raw, json.loads(raw)


def traded_days(payload):
    result = {}
    for row in payload["closingPriceDaily"]:
        if int(row.get("zTotTran", 0)) > 0 and int(row.get("qTotTran5J", 0)) > 0:
            k = str(row["dEven"])
            d = date(int(k[:4]), int(k[4:6]), int(k[6:]))
            result[d] = (int(row["zTotTran"]), int(row["qTotTran5J"]))
    return result


def existing_archives(symbol, instrument, dest, slug):
    known = set()
    for base in (OUT / "raw", ROOT_ARCHIVE / "five_symbols_consolidated_20261209" / "tsetmc" / "trades"):
        known.update(x.parent.name for x in base.glob(f"*/{instrument}.*.json.gz") if x.stat().st_size)
    for base in (dest, ROOT_ARCHIVE / "ayar_1000_gapfill" / "other_symbols_raw" / slug):
        known.update(x.name[:10] for x in base.glob("*.raw.json") if x.stat().st_size)
    for name in ("brsapi", "brsapi_cleaned"):
        for x in (ROOT / "data" / name / "tsetmc-intraday-trades").glob(f"*_{symbol}_*.json"):
            m = re.search(r"_(\d{4})-(\d\d)-(\d\d)_", x.name)
            if m and x.stat().st_size:
                y, mo, d = map(int, m.groups())
                known.add(jdatetime.date(y, mo, d).togregorian().isoformat() if y < 1700
                          else date(y, mo, d).isoformat())
    return known


def run(slug, limit):
    if importlib.metadata.version("pytse-client") != "1.0.0":
        raise RuntimeError("pytse-client 1.0.0 is required")
    from pytse_client import tse_settings
    from pytse_client.tsetmc_api.trade import parse_trade_history, unique_trades

    symbol, instrument, isin = SYMBOLS[slug]
    dest = ROOT_ARCHIVE / "pytse_tsetmc_trades" / instrument
    dest.mkdir(parents=True, exist_ok=True)
    import msvcrt
    with (dest / "download.lock").open("a+b") as lock, requests.Session() as session:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        session.headers.update({"Accept": "application/json", "User-Agent": "TEMCE/1.0"})
        last = [0.0]
        _, identity = request_json(session, tse_settings.TSE_INSTRUMENT_INFO.format(instrument), last)
        item = identity["instrumentInfo"]
        if (item["lVal18AFC"].strip(), str(item["insCode"]), item["instrumentID"]) != (symbol, instrument, isin):
            raise RuntimeError("official symbol / insCode / ISIN mismatch")
        _, calendar = request_json(session, tse_settings.TSE_TICKER_EXPORT_DATA_ADDRESS.format(instrument), last)
        daily = traded_days(calendar)
        wanted = sorted(d for d in daily if d < datetime.now(timezone(timedelta(hours=3, minutes=30))).date())
        known = existing_archives(symbol, instrument, dest, slug)
        emit("queue", symbol=symbol, name=item["lVal30"], instrument=instrument, isin=isin,
             target=len(wanted), first=wanted[0].isoformat() if wanted else None,
             archive=sum(d.isoformat() in known for d in wanted))
        previously_failed = set()
        previously_empty = set()
        for journal in dest.parent.glob(f"{slug}_*.jsonl"):
            for line in journal.read_text(encoding="utf-8").splitlines():
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get("state") == "paused" and event.get("day"):
                    previously_failed.add(event["day"])
                if event.get("state") == "empty" and event.get("day"):
                    previously_empty.add(event["day"])
        wanted.sort(key=lambda d: (d.isoformat() in previously_failed, d))
        saved = exists_db = unknown = no_data = failures = 0
        with closing(db_connect()) as c:
            c.autocommit = True
            with c.cursor() as q:
                q.execute("SET default_transaction_read_only=on")
                q.execute("SET statement_timeout='3000ms'")
                for d in wanted:
                    ds = d.isoformat()
                    target = dest / (ds + ".tsetmc.raw.json")
                    if ds in known or ds in previously_empty or target.exists():
                        continue
                    try:
                        q.execute("""SELECT 1 FROM public.brsapi_intraday_trades
                        WHERE gregorian_date=%s AND (symbol=%s OR ins_id=%s OR instrument_id=%s)
                        LIMIT 1""", (d, symbol, instrument, instrument))
                        if q.fetchone():
                            exists_db += 1
                            continue
                    except Exception as e:
                        if getattr(e, "pgcode", None) != "57014":
                            raise
                        unknown += 1
                        continue
                    if shutil.disk_usage(ROOT).free < FLOOR + MAX_BYTES:
                        raise RuntimeError("disk safety floor")
                    path = tse_settings.TICKER_TRADE_DETAILS.format(index=instrument, date=d.strftime("%Y%m%d"))
                    try:
                        raw, payload = request_json(session, path, last)
                        trades = parse_trade_history(payload)
                    except (requests.RequestException, ValueError, KeyError) as e:
                        emit("paused", day=ds, error=type(e).__name__,
                             http=getattr(getattr(e, "response", None), "status_code", None))
                        failures += 1
                        if getattr(getattr(e, "response", None), "status_code", None) in (401, 403, 429) or failures >= 3:
                            break
                        continue
                    failures = 0
                    if not trades:
                        emit("empty", day=ds)
                        no_data += 1
                        continue
                    if any(t.ins_code not in (None, "", instrument, "0", 0) or t.date not in (None, d)
                           for t in trades):
                        raise RuntimeError("trade identity mismatch")
                    active = unique_trades(trades)
                    volume = sum(t.volume for t in active)
                    with target.open("xb") as f:
                        f.write(raw)
                        f.flush()
                    saved += 1
                    emit("raw_saved", day=ds, symbol=symbol, ins_code=instrument, rows=len(trades),
                         active=len(active), volume=volume, board_match=(len(active), volume) == daily[d],
                         sha256=hashlib.sha256(raw).hexdigest())
                    if saved >= limit:
                        break
        emit("run_finished", saved=saved, existing_db=exists_db, unchecked=unknown, empty=no_data)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--symbol", choices=SYMBOLS, required=True)
    p.add_argument("--limit", type=int, default=1000)
    a = p.parse_args()
    if not 1 <= a.limit <= 1000:
        p.error("limit must be 1..1000")
    run(a.symbol, a.limit)
