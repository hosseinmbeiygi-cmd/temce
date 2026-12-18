"""Build and replay a deterministic Persian Smart Screener QA corpus.

Offline: python scripts/screener_qa_5000.py build --output artifacts/screener_qa
Review:  python scripts/screener_qa_5000.py summary --output artifacts/screener_qa
Replay:  python scripts/screener_qa_5000.py run --output artifacts/screener_qa \
             --base-url http://127.0.0.1:8000 --limit 5 --confirm-run
Use --verify-results to additionally call the actual structured filter route.
Captured answers are application output, not independently verified market facts.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import itertools
import json
import math
import os
import random
import re
import sqlite3
import time
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

CORPUS_SIZE = 5000
CHAT_PATH = "/api/v1/stock-assistant/query"
FILTER_PATH = "/api/v1/screener-v2/filter"
INTERVAL = 2.5  # Below the V2 default 30/min. A lower server limit may still apply.
OPAQUE_LIMIT = 4 * 1024 * 1024
SECRET_KEY = re.compile(r"(?i)^(?:key|api.?key|.*token|password|secret|authorization|cookie)$")
SECRET_URL = re.compile(r"(?i)([?&](?:key|api_key|token|secret|password)=)[^&\s\"']+")
FIELDS = (
    # input alias, server field, near-market threshold series
    ("RSI", "rsi", (15, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80, 85)),
    ("P/E", "pe_ratio", (3, 4, 5, 6, 7, 8, 9, 10, 12, 15, 20, 25, 30, 40)),
    ("ADX", "adx", (10, 15, 18, 20, 22, 25, 28, 30, 35, 40, 45, 50)),
    ("MACD", "macd_histogram", (-50, -25, -10, -5, -1, -.25, 0, .25, 1, 5, 10, 25, 50)),
    ("ATR", "atr_pct", (.5, .75, 1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10)),
    ("BB", "bb_pct", (.1, .15, .2, .25, .3, .35, .4, .45, .5, .55, .6, .65, .7, .75, .8, .9)),
    ("EPS", "eps", (-500, -200, -50, 0, 50, 100, 150, 250, 350, 500, 750, 1000, 1500)),
    ("حجم", "volume", (10_000, 25_000, 50_000, 100_000, 250_000, 500_000, 1_000_000, 5_000_000, 10_000_000, 50_000_000)),
    ("تعداد معاملات", "trade_count", (10, 25, 50, 100, 250, 500, 750, 1000, 2500, 5000, 10_000)),
    ("قیمت", "last_price", (500, 750, 1000, 1500, 2000, 2500, 5000, 7500, 10_000, 25_000, 50_000, 100_000)),
    ("technical score", "technical_score", (20, 30, 40, 45, 50, 55, 60, 65, 70, 75, 80, 90)),
    ("composite score", "composite_score", (20, 30, 40, 45, 50, 55, 60, 65, 70, 75, 80, 90)),
    ("risk score", "risk_score", (10, 15, 20, 30, 40, 45, 50, 55, 60, 65, 70, 75, 80)),
    ("SMC", "smc_score", (15, 25, 35, 40, 45, 50, 55, 60, 65, 70, 75, 85)),
)
OPS = {"<": "lt", ">": "gt", "<=": "lte", ">=": "gte"}
WORDS = ("غربالگر هوشمند: کدام سهم‌ها این شرط را دارند؟", "فیلتر نمادها بر اساس این معیار:",
         "غربالگری بازار؛ سهم‌های منطبق را پیدا کن:", "فیلتر سهام: کدام نمادها منطبق‌اند؟")


def stable(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def criterion(dim, op, value):
    return (f"{dim[0]}{op}{value}", {"field": dim[1], "operator": OPS[op], "value": value})


def corpus():
    rng = random.Random(4521)
    records = []
    for dim in FIELDS:
        for value in dim[2]:
            for op in ("<", ">"):
                records.append(("single", "and", (criterion(dim, op, value),)))
    pairs = list(itertools.combinations(FIELDS, 2))
    groups = []
    for left, right in pairs:
        combinations = list(itertools.product(left[2], right[2], (("<", ">"), (">=", "<=")), ("and", "or")))
        rng.shuffle(combinations)
        groups.append(iter([("pair", logic, (criterion(left, ops[0], vlo), criterion(right, ops[1], vhi)))
                            for vlo, vhi, ops, logic in combinations]))
    for dim in FIELDS:
        for i in range(len(dim[2]) - 2):
            low, high = dim[2][i], dim[2][i + 2]
            records.append(("range", "and", (criterion(dim, ">=", low), criterion(dim, "<=", high))))
    while len(records) < CORPUS_SIZE:
        for group in groups:
            records.append(next(group))
            if len(records) == CORPUS_SIZE:
                break
    rng.shuffle(records)
    cases = []
    for idx, (group, logic, parts) in enumerate(records, 1):
        prefix = WORDS[(idx - 1) % len(WORDS)]
        joiner = " یا " if logic == "or" else " و "
        question = f"{prefix} {joiner.join(x[0] for x in parts)}"
        cases.append({"id": f"SQ{idx:04d}", "group": group, "question": question,
                      "logic": logic, "filters": [x[1] for x in parts]})
    assert len({x["question"] for x in cases}) == CORPUS_SIZE
    assert len({stable([x["logic"], x["filters"]]) for x in cases}) == CORPUS_SIZE
    return cases


def number(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError, OverflowError):
        return None


def signature(rows):
    if not isinstance(rows, list):
        return None
    fields = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("field"), str) or not isinstance(row.get("operator"), str):
            return None
        value = number(row.get("value"))
        if value is None:
            return None
        fields.append((row["field"], row["operator"], value))
    return Counter(fields)


def check_chat(case, result):
    if not isinstance(result, dict) or result.get("success") is not True:
        return ["api_unsuccessful"]
    data = result.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("text"), str) or not data["text"].strip():
        return ["missing_answer"]
    if data.get("type") != "screener":
        return ["wrong_intent"]
    parsed = data.get("data")
    if not isinstance(parsed, dict):
        return ["missing_extracted_criteria"]
    issues = []
    if signature(parsed.get("filters")) != signature(case["filters"]):
        issues.append("filter_criteria_mismatch")
    if parsed.get("filter_logic") != case["logic"]:
        issues.append("filter_logic_mismatch")
    return issues


OPS_PRED = {
    "lt": lambda v, t: v < t, "lte": lambda v, t: v <= t,
    "gt": lambda v, t: v > t, "gte": lambda v, t: v >= t,
}
PRECISION = {"rsi": .005, "adx": .005, "atr_pct": .005, "bb_pct": .00005,
             "macd_histogram": .00005, "technical_score": .00005,
             "composite_score": .00005, "risk_score": .00005, "smc_score": .00005}


def check_rows(case, result):
    data = result.get("data") if isinstance(result, dict) and result.get("success") is True else None
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return {"issues": ["structured_api_unsuccessful"], "checked": 0, "unverifiable": 0}
    items = data["items"]
    issues = []
    n = data.get("total")
    if type(n) is not int or n < len(items):
        issues.append("invalid_page_total")
    if signature(data.get("applied_filters")) != signature(case["filters"]):
        issues.append("structured_echo_mismatch")
    checked, unverifiable = 0, 0
    symbols = set()
    for row in items:
        sym = row.get("symbol") if isinstance(row, dict) else None
        if not isinstance(sym, str) or not sym.strip() or sym in symbols:
            issues.append("invalid_or_duplicate_symbol")
            continue
        symbols.add(sym)
        evidence = []
        for filt in case["filters"]:
            field, target = filt["field"], filt["value"]
            actual = number(row.get(field))
            tolerance = PRECISION.get(field, 0)
            evidence.append(None if actual is None or (tolerance and abs(actual-target) <= tolerance)
                            else OPS_PRED[filt["operator"]](actual, target))
        if (case["logic"] == "and" and False in evidence) or (case["logic"] == "or" and all(v is False for v in evidence)):
            checked += 1
            issues.append("returned_row_violates_filter")
        elif (case["logic"] == "or" and True in evidence) or all(v is True for v in evidence):
            checked += 1
        else:
            unverifiable += 1
    return {"issues": sorted(set(issues)), "checked": checked, "unverifiable": unverifiable}


def redact(obj, token=None):
    if isinstance(obj, dict):
        return {key: "[REDACTED]" if SECRET_KEY.fullmatch(key) else redact(val, token) for key, val in obj.items()}
    if isinstance(obj, list):
        return [redact(val, token) for val in obj]
    if isinstance(obj, str):
        obj = SECRET_URL.sub(r"\1[REDACTED]", obj)
        return obj.replace(token, "[REDACTED]") if token else obj
    return obj


def request(base, path, payload, timeout, token):
    parts = urlsplit(base)
    conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=timeout)
    try:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        conn.request("POST", path, stable(payload).encode("utf-8"), headers)
        response = conn.getresponse()
        raw = response.read(OPAQUE_LIMIT + 1)
        if len(raw) > OPAQUE_LIMIT:
            return response.status, None, "oversize_response"
        try:
            return response.status, redact(json.loads(raw, parse_constant=lambda _: None), token), None
        except (ValueError, UnicodeError):
            # Preserve a short, sanitized diagnostic instead of a potentially private HTML page.
            digest = hashlib.sha256(raw).hexdigest()
            return response.status, {"non_json_sha256": digest, "byte_count": len(raw)}, "invalid_json"
    finally:
        conn.close()


def readonly_local(base):
    parts = urlsplit(base)
    if (parts.scheme != "http" or parts.hostname not in {"localhost", "127.0.0.1", "::1"}
            or parts.username or parts.password or parts.path not in {"", "/"}
            or parts.query or parts.fragment):
        raise ValueError("base URL must be an HTTP loopback origin without path, credentials or query")
    if parts.port is None or parts.port <= 0:
        raise ValueError("Specify the local app port")
    return f"http://{parts.netloc.lower()}"


def rate_limited(status, body):
    if status == 429:
        return True
    if not isinstance(body, dict) or body.get("success") is True:
        return False
    error = body.get("error")
    message = error.get("message", "") if isinstance(error, dict) else error
    return isinstance(message, str) and any(term in message.casefold() for term in ("rate limit", "too many requests"))


def utc_now():
    return datetime.now(UTC).isoformat()


def ensure(directory):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "questions.jsonl"
    cases = corpus()
    content = ("\n".join(map(stable, cases)) + "\n").encode("utf-8")
    try:
        with path.open("xb") as handle:
            handle.write(content)
    except FileExistsError:
        if path.read_bytes() != content:
            raise ValueError("Existing corpus differs; use a different output folder")
    return cases, hashlib.sha256(content).hexdigest()


def opened(directory, origin=None, digest=None, verify=None, interval=None):
    cx = sqlite3.connect(directory / "answers.sqlite", timeout=5)
    cx.execute("PRAGMA synchronous = FULL")
    cx.executescript("""
        CREATE TABLE IF NOT EXISTS config(name TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS answer(
          id TEXT PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL,
          http_status INTEGER, response TEXT, check_json TEXT, filter_http_status INTEGER,
          filter_response TEXT, filter_check_json TEXT
        );
    """)
    if origin is not None:
        with cx:
            cx.execute("BEGIN IMMEDIATE")
            for key, value in {"origin": origin, "corpus_sha256": digest, "verify_results": str(verify), "interval": str(interval)}.items():
                pair = cx.execute("SELECT value FROM config WHERE name=?", (key,)).fetchone()
                if pair and pair[0] != value:
                    raise ValueError(f"Output folder is pinned to a different {key}")
                cx.execute("INSERT OR IGNORE INTO config(name,value) VALUES (?,?)", (key, value))
    return cx


def summarize(cx, path):
    statuses = dict(cx.execute("SELECT status,COUNT(*) FROM answer GROUP BY status"))
    checks = Counter()
    for first, second in cx.execute("SELECT check_json,filter_check_json FROM answer"):
        if first:
            checks.update(json.loads(first))
        if second:
            v = json.loads(second)
            checks.update(v["issues"])
            checks["structured_rows_checked"] += v["checked"]
            checks["structured_rows_unverifiable"] += v["unverifiable"]
    report = {"corpus": CORPUS_SIZE, "attempted": sum(statuses.values()),
              "unattempted": CORPUS_SIZE - sum(statuses.values()), "by_status": statuses,
              "findings": dict(checks)}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(stable(report) + "\n", encoding="utf-8")
    tmp.replace(path)
    return report


def run_cases(cx, cases, origin, limit, interval, timeout, verify, token):
    # One owner across processes. Never automatically resend in-flight/unknown outcomes.
    prior_send = cx.execute("SELECT value FROM config WHERE name='previous_send_unix'").fetchone()
    previous_send = float(prior_send[0]) if prior_send else 0
    hold = cx.execute("SELECT value FROM config WHERE name='rate_hold_until_unix'").fetchone()
    if hold and float(hold[0]) > time.time():
        raise ValueError("Previous rate-limit response: wait at least one minute before resuming")
    if previous_send > time.time():
        raise ValueError("Local wall clock moved backward; could not guarantee request spacing")
    def dispatch(path, payload):
        nonlocal previous_send
        time.sleep(max(0, previous_send + interval - time.time()))
        previous_send = time.time()
        with cx:
            cx.execute("INSERT OR REPLACE INTO config VALUES ('previous_send_unix', ?)", (str(previous_send),))
        return request(origin, path, payload, timeout, token)

    attempted = 0
    for case in cases:
        if attempted == limit:
            break
        with cx:
            inserted = cx.execute("INSERT OR IGNORE INTO answer(id,started_at,status) VALUES (?,?,?)",
                                  (case["id"], utc_now(), "reserved")).rowcount
        if not inserted:
            continue
        attempted += 1
        check1, check2 = [], None
        http1, result1, http2, result2 = None, None, None, None
        stop = False
        try:
            http1, result1, err = dispatch(CHAT_PATH, {"message": case["question"]})
            check1 = [err] if err else check_chat(case, result1)
            stop = http1 != 200 or "api_unsuccessful" in check1
            # Durable first answer before optional second request.
            with cx:
                cx.execute("UPDATE answer SET http_status=?,response=?,check_json=? WHERE id=?",
                           (http1, stable(result1), stable(check1), case["id"]))
            if verify and not stop and not check1:
                payload = {"filters": case["filters"], "logic": case["logic"], "page": 1,
                           "page_size": 15, "include_details": True}
                http2, result2, err = dispatch(FILTER_PATH, payload)
                check2 = check_rows(case, result2)
                if err:
                    check2["issues"].append(err)
                stop = http2 != 200 or "structured_api_unsuccessful" in check2["issues"]
        except (OSError, http.client.HTTPException):
            # Do not save exception text (it can include private URLs).
            check1.append("transport_error")
            stop = True
        status = "stopped_on_error" if stop else "review" if check1 or (check2 and check2["issues"]) else "answered"
        with cx:
            if rate_limited(http1, result1) or rate_limited(http2, result2):
                cx.execute("INSERT OR REPLACE INTO config VALUES ('rate_hold_until_unix', ?)",
                           (str(time.time() + 60),))
            cx.execute("""UPDATE answer SET finished_at=?,status=?,http_status=?,response=?,check_json=?,
                       filter_http_status=?,filter_response=?,filter_check_json=? WHERE id=?""",
                       (utc_now(), status, http1, stable(result1), stable(check1), http2, stable(result2),
                        stable(check2) if check2 is not None else None, case["id"]))
        if stop:
            break
    return attempted


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=("build", "run", "summary"))
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--base-url")
    p.add_argument("--limit", type=int, default=10, help="Maximum new chat questions in this invocation")
    p.add_argument("--interval", type=float, default=INTERVAL)
    p.add_argument("--timeout", type=float, default=25)
    p.add_argument("--verify-results", action="store_true")
    p.add_argument("--confirm-run", action="store_true")
    args = p.parse_args(argv)
    directory = args.output.resolve()
    lock = directory / "run.lock"
    try:
        cases, digest = ensure(directory)
        if args.command == "build":
            print(stable({"questions": CORPUS_SIZE, "sha256": digest, "groups": dict(Counter(x["group"] for x in cases))}))
            return 0
        if args.command == "summary":
            if not (directory / "answers.sqlite").is_file():
                print(stable({"corpus": CORPUS_SIZE, "attempted": 0, "unattempted": CORPUS_SIZE}))
                return 0
            with closing(opened(directory)) as cx:
                print(stable(summarize(cx, directory / "summary.json")))
            return 0
        if not args.confirm_run or not args.base_url:
            raise ValueError("run requires --confirm-run and an explicitly selected local app URL")
        if not (1 <= args.limit <= CORPUS_SIZE and math.isfinite(args.interval) and args.interval >= INTERVAL
                and math.isfinite(args.timeout) and 1 <= args.timeout <= 120):
            raise ValueError("invalid --limit, --interval or --timeout")
        origin = readonly_local(args.base_url)
        # Atomic across runner processes. After a crash inspect the reserved rows,
        # then remove only the stale lock file if no runner exists.
        with lock.open("x", encoding="ascii") as marker:
            marker.write(str(os.getpid()))
        try:
            with closing(opened(directory, origin, digest, args.verify_results, args.interval)) as cx:
                run_cases(cx, cases, origin, args.limit, args.interval, args.timeout, args.verify_results,
                          os.environ.get("TEMCE_SCREENER_QA_TOKEN"))
                print(stable(summarize(cx, directory / "summary.json")))
        finally:
            lock.unlink()
        return 0
    except (ValueError, FileExistsError, sqlite3.Error) as exc:
        p.exit(2, f"{type(exc).__name__}: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
