"""Offline evidence only. Production model/Broker/BacktestSimulator on verified TSE history."""
import argparse
import csv
import hashlib
import json
import math
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import accuracy_score, balanced_accuracy_score, roc_auc_score
from sklearn.preprocessing import StandardScaler

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backtesting.costs.iran_costs import IranTransactionCosts
from backtesting.engine.broker import Broker
from backtesting.engine.simulator import BacktestSimulator
from backtesting.strategies.base import BaseStrategy
from backtesting.types import OrderEvent
from domain.common.enum_types import OrderSide
from domain.trading.iran_costs import buy_rate, sell_rate
from ml.features.technical_features import TechnicalFeatures
from ml.models.shallow.linear_models import LogisticRegressionModel
from ml.types import FeatureMatrix, TargetVector

RAW = [ROOT / "artifacts" / directory / "verified.csv" for directory in (
    "tseclient_verified_history_20261207_final", "tseclient_verified_sidco_20261207")]
ADJ = Path(r"C:\Users\Iran\Documents\TseClient 2.0\Adjusted")
FEATURES = ["ret1", "ret5", "ret20", "range_ratio", "rsi", "macd_ratio", "atr_ratio", "volume_ratio"]
ORIGIN = "2022-11-01"
BOUNDARIES = ("2024-01-01", "2024-07-01", "2025-01-01", "2025-07-01", "2026-01-01",
              "2026-07-01", "2026-12-08")
SCENARIOS = {
    "frictionless_control": (0.0, 0.0, 0.0, 1),
    "canonical_fees_15bp_next_open": (buy_rate("tse_equity"), sell_rate("tse_equity"), 15.0, 1),
    "stress_40bp_two_opens": (buy_rate("tse_equity"), sell_rate("tse_equity"), 40.0, 2),
}
INIT = 30_000_000.0
# Exact file/code/hash evidence: artifacts/tseclient_history_full_20261207_182301.jsonl.
MANIFEST = {
    "IRO1CIDC0001": ("IRO1CIDC0001", "37281199178613855", "e24328fa83e112ea343668be87ec6285ec1cf70342e9ff4bd9b8b980b7c4b253"),
    "IRO1FOLD0001": ("IRO1FOLD0009", "46348559193224090", "ce5b2dd6e19af3842d364153035125d421f4e3a67f8757d86819e8ff3cdba442"),
    "IRO1PNES0001": ("IRO1PNES0000", "7745894403636165", "3c558e2ecf044b248a30e7f160c206a23332b6607160123e03fcc533bab6f86c"),
    "IRO1TAMN0001": ("IRO1TAMN0006", "2400322364771558", "71ba85a58e4ab5bf197829ef868e0a6a60f1f6dcb269bcdcdd54a89dc9188724"),
}

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def read_adjusted(path):
    with path.open(encoding="utf-16", newline="") as f:
        rd = csv.reader(f)
        header = next(rd)
        if header[:7] != ["<TICKER>", "<DTYYYYMMDD>", "<OPEN>", "<HIGH>", "<LOW>", "<CLOSE>", "<VOL>"]:
            raise ValueError("unexpected adjustment schema")
        rows = [(r[1], *map(float, r[2:7])) for r in rd if len(r) >= 7]
    result = pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume"])
    result["date"] = pd.to_datetime(result.date, format="%Y%m%d").dt.strftime("%Y-%m-%d")
    if result.date.duplicated().any():
        raise ValueError("duplicate adjustment dates")
    return result.loc[(result.volume>0) & (result.open>0) & (result.close>0)]

def features(frame):
    src = frame[["close","high","low","volume"]].copy()
    data = TechnicalFeatures().compute(src).data
    p = src.close
    out = pd.DataFrame({"ret1":p.pct_change(), "ret5":p.pct_change(5), "ret20":p.pct_change(20),
                       "range_ratio":(src.high-src.low)/p, "rsi":data.rsi,
                       "macd_ratio":data.macd/p, "atr_ratio":data.atr/p,
                       "volume_ratio":data.volume_ratio})
    return out[FEATURES].replace([np.inf,-np.inf], np.nan)

class LongFlat(BaseStrategy):
    def __init__(self, signal, delay):
        super().__init__()
        self.signal=signal
        self.delay=delay
        self.past=[]
    def reset(self):
        self.past=[]
    def on_bar(self, bar):
        now=bar["timestamp"]
        self.past.append(now)
        j=self.delay-1
        if len(self.past)<=j:
            return []
        decision=self.past[-1-j]
        if decision not in self.signal:
            return []
        want=self.signal[decision]
        key=bar["instrument_id"]
        held=self.ctx.position(key)
        adv=bar["adv"]
        if want and not held:
            qty=min(math.floor(.7*self.ctx.cash/bar["close"]), math.floor(adv*.001))
            side=OrderSide.BUY
        elif not want and held:
            qty=held
            side=OrderSide.SELL
        else:
            return []
        return [OrderEvent(key,side,qty,price=bar["close"],timestamp=now,
                           daily_volume=adv,order_id=decision.isoformat())] if qty>0 else []

def performance(frame, choices, scenario):
    buy,sell,bps,delay=scenario
    dates=list(frame.timestamp)
    picks=dict(zip(dates, map(bool,choices), strict=True))
    # Rebalance to cash at the last test open where possible. Extra replay observations
    # are not used: if execution is restricted the remaining exposure is reported.
    for d in dates[-delay-1:]:
        picks[d]=False
    sim=BacktestSimulator(broker=Broker(cost_model=IranTransactionCosts(
        buy_pct_override=buy,sell_pct_override=sell),slippage_bps=bps,require_daily_volume=True),
        execution_timing="next_open")
    bars=frame[["timestamp","instrument_id","open","close","adv","execution_status"]].to_dict("records")
    r=sim.run(LongFlat(picks,delay), initial_capital=INIT,data=bars)
    if not r.success:
        raise RuntimeError(r.error)
    bt=r.unwrap()
    index={d:i for i,d in enumerate(dates)}
    assert bt.metadata["execution_timing"]=="next_open" and not bt.metadata["close_only_execution_fallback"]
    for trade in bt.trades:
        d=datetime.fromisoformat(trade.order_id)
        assert index[trade.timestamp]-index[d] >= delay
        assert frame.iloc[index[trade.timestamp]].execution_status=="tradable"
        effective_rate=trade.commission/(trade.price*trade.quantity)
        assert math.isclose(effective_rate,buy if trade.side=="buy" else sell,abs_tol=1e-9)
        assert trade.slippage>=0
    nav=np.array([INIT]+[p.nav for p in bt.equity_curve])
    rets=nav[1:]/nav[:-1]-1
    peak=np.maximum.accumulate(nav)
    return {"return_pct":float(100*(nav[-1]/INIT-1)),
            "max_drawdown_pct":float(100*(1-nav/peak).max()),
            "sharpe_252":float(np.mean(rets)/np.std(rets,ddof=1)*np.sqrt(252)) if np.std(rets,ddof=1)>0 else None,
            "fills":len(bt.trades),"nonfillable_pending_observations":bt.metadata["non_fillable_pending_bars"],
            "open_exposure_at_end_pct":float(100*bt.equity_curve[-1].positions_value/nav[-1]),
            "fee_rial_proxy":sum(t.commission for t in bt.trades), "slippage_rial_proxy":sum(t.slippage for t in bt.trades)}

def run():
    raw=pd.concat([pd.read_csv(p,dtype={"ins_code":str},encoding="utf-8-sig") for p in RAW],ignore_index=True)
    raw=raw.loc[raw.trade_date>=ORIGIN]
    qa=[]
    results=[]
    for isin,group in raw.groupby("isin"):
        manifest=MANIFEST.get(isin)
        a={"isin":isin,"ins_code":group.ins_code.iloc[0],"symbol":group.symbol.iloc[0],"raw_rows_in_period":len(group),
           "verified_price_payloads":sorted(set(group.payload_sha256))}
        if len(set(group.ins_code))!=1 or group.trade_date.duplicated().any():
            raise ValueError("mixed or duplicate official identity")
        qa.append(a)
        if len(group)<240 or not manifest:
            a["excluded"]="insufficient verified daily observations or missing adjusted file"
            continue
        vendor_name, canon_id, expected_hash=manifest
        path=ADJ/f"{vendor_name}-a.csv"
        if a["ins_code"]!=canon_id or sha(path)!=expected_hash:
            raise ValueError("exact adjustment manifest mismatch")
        a["verified_vendor_file"]=path.name
        b=group.merge(read_adjusted(path),left_on="trade_date",right_on="date",how="inner",validate="one_to_one")
        ratio=b.close/b.price_close
        valid=(b.volume==b.trade_volume) & np.isfinite(ratio) & (ratio>0)
        for k in ("open","high","low"):
            valid &=(b[k]/b["price_"+k]/ratio-1).abs()<=.005
        a.update({"adjusted_sha256":sha(path),"matched_trade_dates":len(b),
                  "ohlcv_rejected_rows":int((~valid).sum()),"usable_rows":int(valid.sum())})
        if valid.sum()!=len(group):
            a["excluded"]="not all official observations paired with same volume and OHLC shape"
            continue
        b=b.loc[valid].sort_values("date").reset_index(drop=True)
        # This validates adjustment-factor transitions for consecutive paired
        # observations (not corporate-action economics). Large changes are disclosed.
        prev_expected=b.price_yesterday * (b.close/b.price_close)
        jump=(prev_expected/b.close.shift(1)-1).abs()
        a["adjustment_reference_transitions_gt_2pct"]=int((jump>.02).sum())
        a.update({"first":b.date.iloc[0],"last":b.date.iloc[-1],
                  "maximum_calendar_gap_days":int(pd.to_datetime(b.date).diff().dt.days.max())})
        b["timestamp"]=[datetime.fromisoformat(d).replace(tzinfo=timezone(timedelta(hours=3,minutes=30))) for d in b.date]
        b["instrument_id"]=a["ins_code"]
        b["adv"]=b.volume.rolling(20,min_periods=1).mean().clip(lower=1).astype(int)
        b["execution_status"]=np.where((b.high>b.low)&(b.volume>0),"tradable","unknown")
        x=features(b)
        cut=len(b)//2
        np.testing.assert_allclose(x.iloc[:cut],features(b.iloc[:cut]),equal_nan=True,rtol=1e-12)
        # Signal formed at close t, potential entry at open t+1, exit measurement at open t+6.
        # Purge train labels whose outcome reaches the test block.
        target=(b.open.shift(-6)>b.open.shift(-1)).astype(int)
        resolved_dates=b.date.shift(-6)
        for lo,hi in zip(BOUNDARIES[:-1],BOUNDARIES[1:],strict=True):
            train=(b.date<lo)&(resolved_dates<lo)&x.notna().all(axis=1)
            test=(b.date>=lo)&(b.date<hi)&(resolved_dates<hi)&x.notna().all(axis=1)
            if train.sum()<120 or test.sum()<30 or target[train].nunique()<2 or target[test].nunique()<2:
                continue
            scale=StandardScaler().fit(x[train])
            model=LogisticRegressionModel(params={"max_iter":1500,"random_state":42})
            model.fit(FeatureMatrix(pd.DataFrame(scale.transform(x[train]),columns=FEATURES)),TargetVector(target[train],task_type="classification"))
            prediction=model.predict(FeatureMatrix(pd.DataFrame(scale.transform(x[test]),columns=FEATURES)))
            prob=prediction.probabilities[:,1]
            preds=prob>=.5
            assert (resolved_dates[train]<b.date[test].min()).all()
            majority=int(target[train].mean()>=.5)
            hold=b.loc[test].copy()
            scores={}
            for k,scenario in SCENARIOS.items():
                scores[k]={
                    "ml":performance(hold,preds,scenario),
                    "buy_hold":performance(hold,np.ones(len(hold)),scenario),
                    "momentum_20":performance(hold,(x.loc[test,"ret20"]>0).to_numpy(),scenario)}
            results.append({"isin":isin,"symbol":a["symbol"],"test_start":hold.date.iloc[0],"test_end":hold.date.iloc[-1],
                "train_first":b.loc[train,"date"].iloc[0],"train_last_signal":b.loc[train,"date"].iloc[-1],
                "train_last_outcome":resolved_dates[train].iloc[-1],"train_n":int(train.sum()),"test_n":int(test.sum()),
                "balanced_accuracy":float(balanced_accuracy_score(target[test],preds)),
                "auc":float(roc_auc_score(target[test],prob)),"accuracy":float(accuracy_score(target[test],preds)),
                "majority_accuracy":float((target[test]==majority).mean()),"metrics":scores})
    if not results:
        raise RuntimeError("no accepted real-data split - "+json.dumps(qa,ensure_ascii=True))
    summaries={}
    for k in SCENARIOS:
        summaries[k]={}
        for strategy in ("ml","buy_hold","momentum_20"):
            obs=[r["metrics"][k][strategy] for r in results]
            summaries[k][strategy]={"mean_fold_return_pct":float(np.mean([a["return_pct"] for a in obs])),
                "median_fold_return_pct":float(np.median([a["return_pct"] for a in obs])),
                "positive_folds":sum(a["return_pct"]>0 for a in obs),"fills":sum(a["fills"] for a in obs)}
    out={"raw_sha256":{str(p.relative_to(ROOT)):sha(p) for p in RAW},"scenarios_buy_sell_slippage_bps_delay_observations":SCENARIOS,
         "qa":qa,"fold_count":len(results),"holdout_n":sum(r["test_n"] for r in results),
         "mean_auc":float(np.mean([r["auc"] for r in results])),"mean_balanced_accuracy":float(np.mean([r["balanced_accuracy"] for r in results])),
         "mean_accuracy":float(np.mean([r["accuracy"] for r in results])),"mean_majority_accuracy":float(np.mean([r["majority_accuracy"] for r in results])),
         "summary":summaries,"folds":results}
    return out

if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path, help="New output JSON path (not overwritten)")
    args = parser.parse_args()
    result = run()
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=True, indent=2, allow_nan=False)

