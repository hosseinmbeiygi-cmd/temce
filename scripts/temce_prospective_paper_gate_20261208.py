"""Frozen paper-only TEMCE gate. Standard library, no model deserialization or I/O beyond named evidence."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import re
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

FREEZE_UTC = datetime(2026, 12, 8, 20, 30, tzinfo=UTC)
FIRST_ALLOWED = date(2026, 12, 9)
MIN_SESSIONS = 120
MIN_LABELS = 420  # 4 * (120 - 6) maximum before disjoint segments
MIN_FILLS = 40
BLOCK_SIZE = 10  # adjacent dependent market sessions, joint across instruments
BOOTSTRAP_REPS = 5_000
CODES = (
    "2400322364771558", "37281199178613855", "46348559193224090", "7745894403636165",
)
MODEL_SHA = "cf6d011df23c7474d2e7821ef16fe45d437338719cd34084261847386a07f9fb"
SHA = re.compile(r"[0-9a-f]{64}\Z")
SCENARIOS = ("base", "stress")
STRATEGIES = ("candidate", "passive_matched", "momentum")
TEHRAN = ZoneInfo("Asia/Tehran")


def utc(value: str) -> datetime:
    obj = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if obj.tzinfo is None:
        raise ValueError("timestamp lacks time zone")
    return obj.astimezone(UTC)


def digest(value: object) -> None:
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise ValueError("unverified evidence digest")


def finite(value: object, minimum: float, maximum: float) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or not minimum <= value <= maximum:
        raise ValueError(f"expected finite numeric value in [{minimum}, {maximum}]")
    return float(value)


def evidence_key(row: dict) -> str:
    """Integrity of one record, not authentication or proof of time."""
    payload = {k: v for k, v in row.items() if k != "head"}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=True,
                                     allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def drawdown(log_returns: list[float]) -> float:
    level = high_water = worst = 0.0
    for change in log_returns:
        level += change
        high_water = max(high_water, level)
        worst = max(worst, 1.0 - math.exp(level - high_water))
    return worst


def paired_block_lower(spread: list[float]) -> float:
    """One-sided 95% lower aggregate log spread, circular moving-block bootstrap."""
    rng = random.Random(20261208)
    n = len(spread)
    blocks = [[spread[(i+j) % n] for j in range(BLOCK_SIZE)] for i in range(n)]
    simulations = []
    for _ in range(BOOTSTRAP_REPS):
        sample = [x for _ in range(math.ceil(n/BLOCK_SIZE)) for x in blocks[rng.randrange(n)]]
        simulations.append(sum(sample[:n]))
    return sorted(simulations)[int(.05 * len(simulations))]


def classification(labels: list[tuple[int, float]]) -> dict:
    positive = [p for y,p in labels if y == 1]
    negative = [p for y,p in labels if y == 0]
    if len(positive) < 100 or len(negative) < 100:
        raise ValueError("need at least 100 examples of each target class")
    auc = sum((p > q) + .5*(p == q) for p in positive for q in negative) / (len(positive)*len(negative))
    balanced = .5 * (sum(p >= .5 for p in positive)/len(positive) +
                     sum(p < .5 for p in negative)/len(negative))
    return {"auc": auc, "balanced_accuracy": balanced, "observations": len(labels)}


def evaluate(tape: dict, *, now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    if type(tape.get("session_rows")) is not list:
        raise ValueError("provide session_rows[]")
    if tape.get("candidate_sha256") != MODEL_SHA or tape.get("cohort") != list(CODES):
        raise ValueError("candidate or cohort does not match freeze")
    digest(tape.get("calendar_archive_sha256"))
    digest(tape.get("replay_manifest_sha256"))
    rows = tape["session_rows"]
    if len(rows) != MIN_SESSIONS:
        raise ValueError("use exactly the first 120 eligible post-freeze official sessions")
    dates = []
    head = "0"*64
    signals = {}
    totals: Counter = Counter()
    returns = {s: {m: [] for m in STRATEGIES} for s in SCENARIOS}
    for row in rows:
        d = date.fromisoformat(row["session"])
        if d < FIRST_ALLOWED or (dates and d <= dates[-1]):
            raise ValueError("reused or nonchronological session")
        dates.append(d)
        if row["previous_head"] != head or row["head"] != evidence_key(row):
            raise ValueError("paper evidence chain mismatch")
        head = row["head"]
        for item in ("official_session_sha256", "premarket_receipt_sha256", "replay_receipt_sha256"):
            digest(row[item])
        open_at = utc(row["first_executable_open_at"])
        recorded = utc(row["first_independent_receipt_at"])
        if not recorded < open_at <= now or open_at.astimezone(TEHRAN).date() != d:
            raise ValueError("prediction receipt was not locked before the dated open")
        if recorded < FREEZE_UTC or recorded.astimezone(TEHRAN).date() != d:
            raise ValueError("decision receipt must be from the same Tehran session date after protocol freeze")
        eligible = row["signals"]
        if not isinstance(eligible, dict) or set(eligible) != set(CODES):
            raise ValueError("all fixed instruments need an explicit signal or abstention")
        for code, signal in eligible.items():
            if signal is None:
                continue
            asof = utc(signal["latest_feature_at"])
            if asof > recorded or asof.astimezone(TEHRAN).date() >= d:
                raise ValueError("previous-session features only")
            digest(signal["feature_archive_sha256"])
            signals[(d,code)] = finite(signal["probability"], 0.0, 1.0)
        for scenario in SCENARIOS:
            result = row[scenario]
            w = finite(result["candidate_open_exposure"], 0., 1.)
            p = finite(result["matched_open_exposure"], 0., 1.)
            if abs(w-p) > .02+1e-12:
                raise ValueError("passive comparator exposure mismatch exceeds 2 pp")
            for strategy in STRATEGIES:
                x = finite(result["net_returns"][strategy], -.999999, 3.)
                returns[scenario][strategy].append(math.log1p(x))
            count = result["candidate_fills"]
            if type(count) is not int or not 0 <= count <= 2*len(CODES):
                raise ValueError("invalid candidate fill count")
            totals[scenario] += count

    records = tape.get("labels")
    if not isinstance(records,list) or len(records) < MIN_LABELS:
        raise ValueError("insufficient held-out outcome evidence")
    session_pos = {d:i for i,d in enumerate(dates)}
    target_pairs = []
    seen = set()
    label_counts = Counter()
    for obj in records:
        decision = date.fromisoformat(obj["decision_session"])
        outcome = date.fromisoformat(obj["outcome_session"])
        k = (decision,obj["ins_code"])
        if (
            k not in signals or k in seen or outcome not in session_pos
            or session_pos[outcome]-session_pos[decision] != 5
        ):
            raise ValueError("misaligned or duplicate label; no bridging absent sessions")
        seen.add(k)
        label_counts[k[1]] += 1
        digest(obj["official_pair_sha256"])
        label = obj["direction_up"]
        if type(label) is not int or label not in (0,1):
            raise ValueError("expected binary label")
        target_pairs.append((label,signals[k]))
    if min(label_counts[code] for code in CODES) < 95:
        raise ValueError("insufficient labels in a preregistered instrument")
    clf = classification(target_pairs)
    summary = {}
    for scenario,series in returns.items():
        candidate = series["candidate"]
        passive = series["passive_matched"]
        spread = [a-b for a,b in zip(candidate,passive,strict=True)]
        half = len(spread)//2
        summary[scenario] = {
            "net_return_pct": {name:100*math.expm1(sum(v)) for name,v in series.items()},
            "relative_passive_advantage_log": sum(spread),
            "one_sided_95pct_lower_log_advantage": paired_block_lower(spread),
            "positive_passive_advantage_both_halves": min(sum(spread[:half]),sum(spread[half:])) > 0,
            "drawdown_increase_vs_passive": drawdown(candidate)-drawdown(passive),
            "fills": totals[scenario],
        }
    base, stress = summary["base"],summary["stress"]
    checks = {
        "base_passive_advantage_ci_positive": base["one_sided_95pct_lower_log_advantage"] > 0,
        "base_min_total_net_edge_1pp": base["net_return_pct"]["candidate"]-base["net_return_pct"]["passive_matched"] >= 1.,
        "stress_passive_advantage_positive": stress["relative_passive_advantage_log"] > 0,
        "base_beats_momentum": base["net_return_pct"]["candidate"] > base["net_return_pct"]["momentum"],
        "stable_both_halves": base["positive_passive_advantage_both_halves"],
        "drawdown_increase_at_most_5pp": max(base["drawdown_increase_vs_passive"],stress["drawdown_increase_vs_passive"]) <= .05,
        "min_realistic_paper_fills": min(totals.values()) >= MIN_FILLS,
        "auc_at_least_0_52": clf["auc"] >= .52,
        "balanced_accuracy_at_least_0_51": clf["balanced_accuracy"] >= .51,
    }
    return {
        "status": "paper_thresholds_met_external_attestation_required" if all(checks.values()) else "paper_thresholds_not_met",
        "production_promotion": False,
        "transcript_timestamp_and_source_match_independently_verified": False,
        "paper_checks": checks, "classification": clf, "scenarios": summary,
        "first_session": dates[0].isoformat(), "last_session":dates[-1].isoformat(), "chain_head":head,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tape",type=Path,help="Independently archived prospective paper replay")
    ap.add_argument("--output",type=Path,help="New JSON output path")
    a = ap.parse_args()
    if a.tape:
        try:
            with a.tape.open(encoding="utf-8") as f:
                report = evaluate(json.load(f))
        except (ValueError,KeyError,TypeError,AttributeError) as exc:
            report = {"status":"paper_evidence_invalid_or_insufficient","reason":str(exc),"production_promotion":False}
    else:
        report = {"status":"awaiting_prospective_sessions","earliest":FIRST_ALLOWED.isoformat(),
                  "frozen_sha256":MODEL_SHA,"minimum_sessions":MIN_SESSIONS,
                  "minimum_labels":MIN_LABELS,"production_promotion":False}
    if a.output:
        with a.output.open("x",encoding="utf-8") as f:
            json.dump(report,f,ensure_ascii=False,allow_nan=False,indent=2)
            f.write("\n")
    else:
        print(json.dumps(report,ensure_ascii=False,allow_nan=False,indent=2))

if __name__ == "__main__":
    main()

