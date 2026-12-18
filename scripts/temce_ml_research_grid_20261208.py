"""Offline TEMCE model search. No network, database, model registry, or live orders."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import itertools
import json
import os
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

for variable in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS"):
    os.environ[variable] = "1"

import backfill_official_daily_gaps_20261208 as daily
import import_local_tseclient_daily as source
import joblib
import numpy as np
import pandas as pd
import real_walkforward_acceptance_20261208 as native
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import balanced_accuracy_score, roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

CACHE = native.ROOT / "artifacts/tsetmc_daily_gap_backfill_20261208"
ORIGIN, LOCK, END = "2022-11-01", "2026-07-01", "2026-12-08"
DEV = ("2024-01-01", "2024-07-01", "2025-01-01", "2025-07-01", "2026-01-01", LOCK)
TEHRAN = timezone(timedelta(hours=3, minutes=30))
BASE = "canonical_fees_15bp_next_open"
STRESS = "stress_40bp_two_opens"
CORE = tuple(native.FEATURES)
EXTRA = ("overnight", "intraday", "swing_vol", "turnover_rel", "count_rel", "gap_days")
SETS = (CORE, CORE + EXTRA, ("ret1", "ret5", "ret20", "range_ratio", "volume_ratio") + EXTRA)
HORIZONS = (2, 5, 10)
MODELS = (
    tuple(("logistic", c, w) for c, w in itertools.product((.004, .02, .1, .5, 2, 10), (False, True)))
    + tuple(("histogram", depth, leaves) for depth, leaves in itertools.product((2, 4), (9, 20)))
)
POLICIES = tuple(itertools.product((.50, .53, .56, .59), (.40, .45, .48, .50)))


def frozen_inputs():
    catalog, names = source.catalog()
    candidates = {}
    for vendor, identities in sorted(catalog.items()):
        if len(identities) != 1:
            continue
        ident = next(iter(identities))
        if len(names[source.norm(ident[2])]) != 1:
            continue
        path = source.ADJ / (vendor + "-a.csv")
        if path.is_file() and (ident[0] not in candidates or vendor == ident[1]):
            candidates[ident[0]] = (ident, path)
    results, rejected = [], {}
    for raw_path in sorted(CACHE.glob("*.json.gz")):
        code, digest, *_ = raw_path.name.split(".")
        if code not in candidates:
            continue
        ident, adjusted_path = candidates[code]
        try:
            with gzip.open(raw_path, "rb") as f:
                payload = f.read(16 * 1024 * 1024 + 1)
            if len(payload) > 16 * 1024 * 1024 or hashlib.sha256(payload).hexdigest() != digest:
                raise ValueError("official digest mismatch")
            raw, _, _, _ = daily.decode(payload, ident, datetime(2026, 12, 8, 12, tzinfo=UTC))
            adj, _, adj_hash = source.read_bars(adjusted_path, ident, True)
            results.append((ident, raw, adj, digest, adj_hash))
        except (OSError, ValueError, ArithmeticError) as exc:
            rejected[code] = str(exc)
    return results, rejected


def feature_frame(b):
    x = native.features(b)
    p = b.close
    x["overnight"] = b.open / p.shift() - 1
    x["intraday"] = p / b.open - 1
    x["swing_vol"] = p.pct_change().rolling(20).std()
    x["turnover_rel"] = b.value / b.value.rolling(20).median()
    x["count_rel"] = b.trade_count / b.trade_count.rolling(20).median()
    x["gap_days"] = pd.to_datetime(b.date).diff().dt.days.clip(upper=30)
    return x.replace([np.inf, -np.inf], np.nan)


def prepare(inputs):
    frames, coverage = [], []
    for ident, raw, adj, digest, adj_hash in inputs:
        code, isin, symbol, *_ = ident
        dts = sorted(d for d in raw if ORIGIN <= d.isoformat() < END)
        rows = []
        segment = 0
        previous = None
        for day in dts:
            q, a = raw[day], adj.get(day)
            if a is None or not source.paired(q, a):
                previous = None
                segment += 1
                continue
            op, hi, lo, close, _, _ = a.prices
            if previous is not None:
                # A raw previous-reference reset is safe only when the adjusted reference remains continuous.
                near_reference = q.prices[5] * close / q.prices[3]
                if (day - previous[0]).days > 21 or abs(near_reference / previous[1] - 1) > .02:
                    segment += 1
            previous = (day, close)
            rows.append((code, isin, symbol, day.isoformat(), float(op), float(hi), float(lo),
                         float(close), q.volume, q.count, float(q.value), segment))
        if len(rows) < 220:
            continue
        b = pd.DataFrame(rows, columns=("instrument_id", "isin", "symbol", "date", "open", "high",
                                        "low", "close", "volume", "trade_count", "value", "segment"))
        coverage.append({"id": code, "isin": isin, "symbol": symbol, "raw_sha256": digest,
                         "adjusted_sha256": adj_hash, "checked_days": len(dts), "paired_days": len(b)})
        blocks = []
        for _, q in b.groupby("segment"):
            if len(q) < 45:
                continue
            q = q.reset_index(drop=True)
            x = feature_frame(q)
            n = len(q) // 2
            np.testing.assert_allclose(x.iloc[:n], feature_frame(q.iloc[:n]), equal_nan=True)
            q = q.join(x)
            q["timestamp"] = [datetime.fromisoformat(d).replace(tzinfo=TEHRAN) for d in q.date]
            q["adv"] = q.volume.rolling(20, min_periods=1).mean().clip(lower=1).astype(int)
            q["execution_status"] = np.where(q.high > q.low, "tradable", "unknown")
            for h in HORIZONS:
                q[f"outcome{h}"] = q.date.shift(-(h + 1))
                q[f"y{h}"] = (q.open.shift(-(h + 1)) > q.open.shift(-1)).astype(int)
            blocks.append(q)
        frames.extend(blocks)
    if not frames:
        raise RuntimeError("No contiguous, verified paired history")
    return pd.concat(frames, ignore_index=True), coverage


def estimator(cfg):
    family, first, second = cfg
    if family == "logistic":
        return make_pipeline(StandardScaler(), LogisticRegression(
            C=first, class_weight="balanced" if second else None, max_iter=600))
    return HistGradientBoostingClassifier(max_depth=first, min_samples_leaf=second,
                                          max_iter=55, l2_regularization=1.2, random_state=87)


def partitions(df, columns, h, lo, hi):
    usable = df[list(columns)].notna().all(axis=1)
    outcome = df[f"outcome{h}"].fillna("9999")
    train = usable & (df.date < lo) & (outcome < lo)
    score = usable & (df.date >= lo) & (df.date < hi) & (outcome < hi)
    if (outcome[train] >= lo).any():
        raise RuntimeError("label leakage")
    return train, score


def positions(prob, enter, leave):
    answer = []
    active = False
    for p in prob:
        if np.isfinite(p):
            active = p >= (leave if active else enter)
        answer.append(active)
    return np.array(answer, dtype=bool)


def proxy(frame, signals, scenario):
    buy, sell, bps, delay = scenario
    open_ = frame.open.to_numpy()
    tradable = frame.execution_status.to_numpy() == "tradable"
    at_open = np.zeros(len(frame))
    at_open[delay:] = .7 * signals[:-delay]
    latest = np.maximum.accumulate(np.where(tradable, np.arange(len(frame)), -1))
    actual = np.where(latest >= 0, at_open[np.maximum(latest, 0)], 0.)
    changes = np.diff(actual, prepend=0.)
    rates = np.where(changes > 0, buy, sell) + bps / 10000
    gross = 1 + actual[:-1] * (open_[1:] / open_[:-1] - 1)
    growth = np.prod(1 - abs(changes) * rates) * np.prod(gross)
    growth *= 1 - actual[-1] * (sell + bps / 10000)
    return float(100 * (growth - 1))


def panels(df, lo, hi):
    active = df[(df.date >= lo) & (df.date < hi)]
    return [p for _, p in active.groupby(["instrument_id", "segment"], sort=True) if len(p) >= 30]


def generate(df, h, cols, cfg, lo, hi):
    train, score = partitions(df, cols, h, lo, hi)
    y = df[f"y{h}"]
    if train.sum() < 240 or score.sum() < 30 or y[train].nunique() < 2:
        return None
    model = estimator(cfg).fit(df.loc[train, list(cols)], y[train])
    pr = pd.Series(np.nan, index=df.index)
    pr.loc[score] = model.predict_proba(df.loc[score, list(cols)])[:, 1]
    return pr, model, int(train.sum())


def simulate(df, pr, h, policy, lo, hi, full):
    _, _, _, delay = native.SCENARIOS[BASE]
    results = []
    for p in panels(df, lo, hi):
        probs = pr.reindex(p.index).to_numpy()
        valid = np.isfinite(probs)
        if valid.sum() < 20:
            continue
        y = p.loc[valid, f"y{h}"].to_numpy()
        values = probs[valid]
        picks = positions(probs, *policy)
        hold = np.ones(len(p), dtype=bool)
        momentum = (p.ret20 > 0).to_numpy()
        # Native simulator closes causally from the full replay, including unscored terminal bars.
        runners = {}
        for key in (BASE, STRESS):
            s = native.SCENARIOS[key]
            strategies = {}
            for name, signal in (("ml", picks), ("hold", hold), ("momentum", momentum)):
                if full:
                    strategies[name] = native.performance(p, signal, s)
                else:
                    bounded = signal.copy()
                    bounded[-s[-1] - 1:] = False
                    strategies[name] = proxy(p, bounded, s)
            runners[key] = strategies
        results.append({"symbol": p.symbol.iloc[0], "ins_code": p.instrument_id.iloc[0],
                        "start": p.date.iloc[0], "end": p.date.iloc[-1], "n": int(valid.sum()),
                        "auc": float(roc_auc_score(y, values)) if len(set(y)) == 2 else None,
                        "balanced_accuracy": float(balanced_accuracy_score(y, values >= .5))
                        if len(set(y)) == 2 else None, "scores": runners})
    return results


def aggregate(results, full):
    def v(r, scenario, name):
        x = r["scores"][scenario][name]
        return x["return_pct"] if full else x

    if not results:
        return {}
    summary = {}
    for key in (BASE, STRESS):
        ml = [v(r, key, "ml") for r in results]
        hold = [v(r, key, "hold") for r in results]
        mom = [v(r, key, "momentum") for r in results]
        res = {"ml": float(np.mean(ml)), "hold": float(np.mean(hold)), "momentum": float(np.mean(mom)),
               "beat_hold": int(sum(a > b for a, b in zip(ml, hold, strict=True))),
               "beat_momentum": int(sum(a > b for a, b in zip(ml, mom, strict=True))),
               "mean_excess_over_best_baseline": float(np.mean(
                   [a - max(b, c) for a, b, c in zip(ml, hold, mom, strict=True)]))}
        if full:
            res["fills"] = sum(row["scores"][key]["ml"]["fills"] for row in results)
            res["worst_drawdown"] = max(row["scores"][key]["ml"]["max_drawdown_pct"] for row in results)
        summary[key] = res
    for metric in ("auc", "balanced_accuracy"):
        valid = [r[metric] for r in results if r[metric] is not None]
        summary[metric] = float(np.mean(valid)) if valid else None
    return summary


def dump(path, obj):
    payload = json.dumps(obj, ensure_ascii=True, indent=2, allow_nan=False)
    with path.open("x", encoding="utf-8") as f:
        f.write(payload)


def main(out):
    out.mkdir(exist_ok=False, parents=False)
    inputs, rejected = frozen_inputs()
    df, coverage = prepare(inputs)
    development = df[df.date < LOCK]
    panel_map = {(lo, hi): panels(development, lo, hi)
                 for lo, hi in zip(DEV[:-1], DEV[1:], strict=True)}
    tried = []
    for h, cols, config in itertools.product(HORIZONS, SETS, MODELS):
        by_policy = {p: [] for p in POLICIES}
        for lo, hi in panel_map:
            result = generate(development, h, cols, config, lo, hi)
            if result is None:
                continue
            prob = result[0]
            # Precompute each fold's classification stats once, not once per entry/exit policy.
            for frame in panel_map[lo, hi]:
                pr = prob.reindex(frame.index).to_numpy()
                valid = np.isfinite(pr)
                if valid.sum() < 20:
                    continue
                y = frame.loc[valid, f"y{h}"]
                if y.nunique() != 2:
                    continue
                auc = float(roc_auc_score(y, pr[valid]))
                acc = float(balanced_accuracy_score(y, pr[valid] >= .5))
                baseline = {}
                for key in (BASE, STRESS):
                    setting = native.SCENARIOS[key]
                    hold = np.ones(len(frame), dtype=bool)
                    mom = (frame.ret20 > 0).to_numpy(copy=True)
                    hold[-setting[-1] - 1:] = False
                    mom[-setting[-1] - 1:] = False
                    baseline[key] = (proxy(frame, hold, setting), proxy(frame, mom, setting))
                for policy in POLICIES:
                    states = positions(pr, *policy)
                    scores = {}
                    for key in (BASE, STRESS):
                        setting = native.SCENARIOS[key]
                        bounded = states.copy()
                        bounded[-setting[-1] - 1:] = False
                        hold, mom = baseline[key]
                        scores[key] = {"ml": proxy(frame, bounded, setting), "hold": hold, "momentum": mom}
                    by_policy[policy].append({"auc": auc, "balanced_accuracy": acc, "scores": scores})
        for policy, results in by_policy.items():
            if len(results) < 5:
                continue
            stat = aggregate(results, False)
            # Reward consistent net outperformance and penalize negative absolute return. No holdout input.
            rank = min(stat[s]["mean_excess_over_best_baseline"] for s in (BASE, STRESS))
            rank += 2 * (stat["balanced_accuracy"] - .5)
            if all(stat[s]["ml"] == 0 for s in (BASE, STRESS)):
                rank -= 2
            tried.append({"rank": rank, "h": h, "cols": cols, "config": config, "policy": policy,
                          "development_panels": len(results), "proxy": stat})
        if config == MODELS[-1]:
            print(f"search checkpoint: horizon={h} features={len(cols)} cases={len(tried)}", flush=True)
    if not tried:
        raise RuntimeError("No trainable development scenarios")
    # Re-rank a small, model-diverse shortlist using the actual Broker before opening final evaluation.
    shortlist = []
    seen = set()
    for row in sorted(tried, key=lambda x: -x["rank"]):
        unique = row["h"], row["cols"], row["config"]
        if row["h"] != 5 or unique in seen:
            continue
        seen.add(unique)
        shortlist.append(row)
        if len(shortlist) == 6:
            break
    incumbent = {"h": 5, "cols": CORE, "config": ("logistic", 1., False), "policy": (.5, .5)}
    for row in [*shortlist, incumbent]:
        results = []
        for lo, hi in panel_map:
            gen = generate(development, row["h"], row["cols"], row["config"], lo, hi)
            if gen is not None:
                results.extend(simulate(development, gen[0], row["h"], row["policy"], lo, hi, True))
        row["native_development"] = aggregate(results, True)
        row["native_panels"] = len(results)
        if not results:
            raise RuntimeError("Native development replay produced no results")
        row["native_rank"] = min(row["native_development"][s]["mean_excess_over_best_baseline"]
                                 for s in (BASE, STRESS))
    winner = max(shortlist, key=lambda r: r["native_rank"])
    dump(out / "selection_before_holdout.json", {"config": winner, "incumbent": incumbent,
         "search_completed": len(tried), "shortlist": shortlist, "holdout": [LOCK, END],
         "minimum_risk_checks": "costed baseline comparisons, latency, no zero fills"})
    dump(out / "development_grid.json", sorted(tried, key=lambda x: -x["rank"]))

    comparison = {}
    for name, row in (("candidate", winner), ("pooled_logistic_reference", incumbent)):
        gen = generate(df, row["h"], row["cols"], row["config"], LOCK, END)
        if gen is None:
            raise RuntimeError("No viable final out-of-sample replay")
        probs, model, n = gen
        # Same final scoring dates (longest horizon) for candidate and comparator; no shortened replay.
        common_mask = df[f"outcome{max(winner['h'], incumbent['h'])}"].fillna("9999") < END
        common_mask &= df[list(set(winner["cols"]) | set(incumbent["cols"]))].notna().all(axis=1)
        probs = probs.where(common_mask)
        replay = simulate(df, probs, row["h"], row["policy"], LOCK, END, True)
        comparison[name] = {"training_rows": n, "holdout_panels": len(replay),
                            "holdout_rows": sum(r["n"] for r in replay),
                            "aggregate": aggregate(replay, True), "panels": replay}
        if name == "candidate":
            joblib.dump({"model": model, "features": row["cols"], "horizon": row["h"],
                         "policy": row["policy"], "train_before": LOCK,
                         "research_only": True}, out / "candidate_research_only.joblib")
    trial, ref = (comparison[n]["aggregate"] for n in ("candidate", "pooled_logistic_reference"))
    same_target = winner["h"] == incumbent["h"]
    eligible = bool(same_target and trial and ref and trial["balanced_accuracy"] is not None
                    and ref["balanced_accuracy"] is not None and trial["balanced_accuracy"] >= .53
                    and trial["balanced_accuracy"] > ref["balanced_accuracy"] and all(
        trial[s]["fills"] > 0
        and trial[s]["ml"] > max(trial[s]["hold"], trial[s]["momentum"], ref[s]["ml"], 0.)
        and trial[s]["worst_drawdown"] <= ref[s]["worst_drawdown"] for s in (BASE, STRESS)))
    dump(out / "holdout_report.json", {"bounds": [LOCK, END], "coverage": coverage,
         "rejected": rejected, "searched": len(tried), "same_target": same_target,
         "meets_research_threshold": eligible, "production_promotion": False, "comparison": comparison})
    print(f"search={len(tried)}, paired_symbols={len(coverage)}, research_threshold={eligible}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    main(parser.parse_args().output)

