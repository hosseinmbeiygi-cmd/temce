"use client";

import { useState } from "react";
import { AlertTriangle, CheckCircle2, Loader2, ShieldCheck } from "lucide-react";
import {
  evaluateProductSignal,
  evaluateProductSignalFromMarket,
  fetchAuthoritativeOptionSnapshot,
  type ProductSignalResponse,
} from "@/lib/options-api";

type AssetClass = "option" | "gold" | "silver";

const REASONS: Record<string, string> = {
  accuracy_sample_insufficient: "نمونهٔ اعتبارسنجی خارج‌ازنمونه کافی نیست",
  accuracy_below_target: "دقت تاریخی به حد ۷۰٪ نرسیده است",
  snapshot_not_attested: "این snapshot از مسیر امن سرور تأیید نشده است",
  data_not_confirmed: "داده هنوز تأیید نشده است",
  data_stale: "داده کهنه است",
  option_quote_incomplete: "مظنهٔ bid/ask اختیار ناقص است",
  risk_reward_unavailable: "نسبت سود به ریسک از استراتژی تأییدشده در دسترس نیست",
  risk_free_rate_unavailable: "نرخ بدون‌ریسک معتبر در snapshot وجود ندارد",
  risk_free_rate_invalid: "نرخ بدون‌ریسک خارج از بازهٔ معتبر است",
  risk_free_source_unavailable: "منبع نرخ بدون‌ریسک ثبت نشده است",
  trade_plan_unavailable: "طرح معامله شامل ورود، حد ضرر و حد سود کامل نیست",
  trade_plan_invalid: "مقادیر ورود/حد ضرر/حد سود نامعتبر است",
  trade_plan_inconsistent: "ترتیب ورود، حد ضرر و حد سود با جهت معامله سازگار نیست",
  implied_volatility_unavailable: "IV معتبر از منبع تأییدشده در دسترس نیست",
  option_expired: "اختیار منقضی شده است",
  option_expiry_invalid: "سررسید اختیار نامعتبر است",
  option_type_invalid: "نوع اختیار call/put نامعتبر است",
  option_strike_invalid: "قیمت اعمال نامعتبر است",
  underlying_price_invalid: "قیمت دارایی پایه نامعتبر است",
  implied_volatility_invalid: "نوسان ضمنی نامعتبر است",
  liquidity_not_sufficient: "نقدشوندگی کافی نیست",
  risk_reward_below_minimum: "نسبت سود به ریسک کمتر از ۱٫۵ است",
  no_directional_edge: "برتری جهت‌دار قابل اتکا وجود ندارد",
  signal_score_below_target: "امتیاز شواهد به حد ورود نرسیده است",
  signal_tracking_unavailable: "ثبت outcome سیگنال برای ممیزی آینده در دسترس نیست؛ ورود مسدود شد",
  authoritative_snapshot_unavailable: "برای این نماد snapshot معتبر بازار در سرور موجود نیست",
};

function Field({ label, value, onChange, type = "number" }: { label: string; value: string; onChange: (value: string) => void; type?: "text" | "number" | "date" }) {
  return (
    <label className="space-y-1 text-[10px] text-slate-400">
      <span>{label}</span>
      <input
        type={type}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-slate-100 outline-none focus:border-emerald-500"
      />
    </label>
  );
}

export default function MarketSignalGate({ assetClass = "option" }: { assetClass?: AssetClass }) {
  const [symbol, setSymbol] = useState(assetClass === "option" ? "نماد اختیار" : assetClass === "gold" ? "IR_GOLD_18K" : "XAGUSD");
  const [lastPrice, setLastPrice] = useState("100");
  const [trend, setTrend] = useState("0.8");
  const [riskReward, setRiskReward] = useState("2");
  const [liquidity, setLiquidity] = useState("0.9");
  const [entryPrice, setEntryPrice] = useState("101");
  const [stopLossPrice, setStopLossPrice] = useState("90");
  const [target1Price, setTarget1Price] = useState("120");
  const [riskFreeRate, setRiskFreeRate] = useState("0.30");
  const [optionType, setOptionType] = useState<"call" | "put">("call");
  const [strike, setStrike] = useState("100");
  const [underlyingPrice, setUnderlyingPrice] = useState("102");
  const [expiry, setExpiry] = useState("2099-12-31");
  const [bid, setBid] = useState("99");
  const [ask, setAsk] = useState("101");
  const [impliedVolatility, setImpliedVolatility] = useState("0.35");
  const [serverSnapshot, setServerSnapshot] = useState<Record<string, unknown> | null>(null);
  const [snapshotSignature, setSnapshotSignature] = useState<string | null>(null);
  const [snapshotLoading, setSnapshotLoading] = useState(false);
  const [snapshotError, setSnapshotError] = useState("");
  const [result, setResult] = useState<ProductSignalResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  function invalidateServerSnapshot() {
    setServerSnapshot(null);
    setSnapshotSignature(null);
  }

  async function loadAuthoritativeSnapshot() {
    setSnapshotLoading(true);
    setSnapshotError("");
    try {
      const response = await fetchAuthoritativeOptionSnapshot(symbol);
      const data = response.data;
      if (!data?.snapshot || !data.snapshot_signature) {
        setServerSnapshot(null);
        setSnapshotSignature(null);
        setSnapshotError("برای این نماد snapshot معتبر و تازه‌ای در سرور پیدا نشد.");
        return;
      }
      const snapshot = data.snapshot;
      setServerSnapshot(snapshot);
      setSnapshotSignature(data.snapshot_signature);
      if (typeof snapshot.last_price === "number") setLastPrice(String(snapshot.last_price));
      if (typeof snapshot.trend_strength === "number") setTrend(String(snapshot.trend_strength));
      if (typeof snapshot.liquidity_score === "number") setLiquidity(String(snapshot.liquidity_score));
      if (typeof snapshot.option_type === "string" && (snapshot.option_type === "call" || snapshot.option_type === "put")) setOptionType(snapshot.option_type);
      if (typeof snapshot.strike === "number") setStrike(String(snapshot.strike));
      if (typeof snapshot.underlying_price === "number") setUnderlyingPrice(String(snapshot.underlying_price));
      if (typeof snapshot.expiry === "string") setExpiry(snapshot.expiry);
      if (typeof snapshot.bid === "number") setBid(String(snapshot.bid));
      if (typeof snapshot.ask === "number") setAsk(String(snapshot.ask));
      setImpliedVolatility(typeof snapshot.implied_volatility === "number" ? String(snapshot.implied_volatility) : "");
      setRiskReward(typeof snapshot.risk_reward === "number" ? String(snapshot.risk_reward) : "");
      setEntryPrice(typeof snapshot.entry_price === "number" ? String(snapshot.entry_price) : "");
      setStopLossPrice(typeof snapshot.stop_loss_price === "number" ? String(snapshot.stop_loss_price) : "");
      setTarget1Price(typeof snapshot.target1_price === "number" ? String(snapshot.target1_price) : "");
      setRiskFreeRate(typeof snapshot.risk_free_rate === "number" ? String(snapshot.risk_free_rate) : "");
    } catch (err) {
      setServerSnapshot(null);
      setSnapshotSignature(null);
      setSnapshotError(err instanceof Error ? err.message : "دریافت snapshot سرور ناموفق بود");
    } finally {
      setSnapshotLoading(false);
    }
  }

  async function submit() {
    setLoading(true);
    setError("");
    try {
      const manualSnapshot = {
          asset_class: assetClass,
          symbol,
          source: "manual-input",
          observed_at: new Date().toISOString(),
          status: "manual",
          last_price: Number(lastPrice),
          trend_strength: Number(trend),
          risk_reward: Number(riskReward),
          liquidity_score: Number(liquidity),
          entry_price: Number(entryPrice),
          stop_loss_price: Number(stopLossPrice),
          target1_price: Number(target1Price),
          ...(assetClass === "option"
            ? {
                option_type: optionType,
                strike: Number(strike),
                underlying_price: Number(underlyingPrice),
                expiry,
                bid: Number(bid),
                ask: Number(ask),
                implied_volatility: Number(impliedVolatility),
                risk_free_rate: Number(riskFreeRate),
                risk_free_source: "manual-input",
              }
            : {}),
        };
      const response = await evaluateProductSignal({
        snapshot: serverSnapshot ?? manualSnapshot,
        ...(serverSnapshot && snapshotSignature ? { snapshot_signature: snapshotSignature } : {}),
        target_accuracy: 0.7,
        minimum_accuracy_sample: 30,
      });
      setResult(response.data ?? null);
    } catch (err) {
      setResult(null);
      setError(err instanceof Error ? err.message : "اعتبارسنجی انجام نشد");
    } finally {
      setLoading(false);
    }
  }

  async function generateFromMarket() {
    setLoading(true);
    setError("");
    try {
      const response = await evaluateProductSignalFromMarket({
        symbol,
        asset_class: assetClass,
        target_accuracy: 0.7,
        minimum_accuracy_sample: 30,
      });
      setResult(response.data ?? null);
    } catch (err) {
      setResult(null);
      setError(err instanceof Error ? err.message : "دریافت سیگنال از بازار ناموفق بود");
    } finally {
      setLoading(false);
    }
  }

  return (
    <section className="rounded-2xl border border-slate-800 bg-slate-900 p-4 space-y-4">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h3 className="text-sm font-black text-slate-100">دروازهٔ سیگنال {assetClass === "option" ? "آپشن" : assetClass === "gold" ? "طلا" : "نقره"}</h3>
          <p className="mt-1 text-[10px] leading-5 text-slate-500">فقط با دادهٔ تأییدشده و دقت out-of-sample حداقل ۷۰٪ اجازهٔ ورود می‌دهد.</p>
          <p className="text-[10px] leading-5 text-sky-300">این فرم برای بررسی ورودی است؛ فقط snapshot امضاشدهٔ سرور می‌تواند سیگنال قطعی بسازد.</p>
        </div>
        <ShieldCheck size={18} className="text-emerald-400" />
      </div>

      <div className="grid grid-cols-2 gap-2 md:grid-cols-6">
        <Field label="نماد" value={symbol} onChange={(value) => { invalidateServerSnapshot(); setSymbol(value); }} type="text" />
        <Field label="قیمت" value={lastPrice} onChange={(value) => { invalidateServerSnapshot(); setLastPrice(value); }} />
        <Field label="روند -۱ تا ۱" value={trend} onChange={(value) => { invalidateServerSnapshot(); setTrend(value); }} />
        <Field label="R/R" value={riskReward} onChange={(value) => { invalidateServerSnapshot(); setRiskReward(value); }} />
        <Field label="ورود" value={entryPrice} onChange={(value) => { invalidateServerSnapshot(); setEntryPrice(value); }} />
        <Field label="حد ضرر" value={stopLossPrice} onChange={(value) => { invalidateServerSnapshot(); setStopLossPrice(value); }} />
        <Field label="حد سود" value={target1Price} onChange={(value) => { invalidateServerSnapshot(); setTarget1Price(value); }} />
        {assetClass === "option" && <Field label="نرخ بدون‌ریسک" value={riskFreeRate} onChange={(value) => { invalidateServerSnapshot(); setRiskFreeRate(value); }} />}
        <Field label="نقدشوندگی ۰ تا ۱" value={liquidity} onChange={(value) => { invalidateServerSnapshot(); setLiquidity(value); }} />
        {assetClass === "option" && (
          <>
            <label className="space-y-1 text-[10px] text-slate-400">
              <span>نوع اختیار</span>
              <select
                aria-label="نوع اختیار"
                value={optionType}
                onChange={(event) => { invalidateServerSnapshot(); setOptionType(event.target.value as "call" | "put"); }}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-slate-100 outline-none focus:border-emerald-500"
              >
                <option value="call">Call</option>
                <option value="put">Put</option>
              </select>
            </label>
            <Field label="قیمت اعمال" value={strike} onChange={(value) => { invalidateServerSnapshot(); setStrike(value); }} />
            <Field label="قیمت دارایی پایه" value={underlyingPrice} onChange={(value) => { invalidateServerSnapshot(); setUnderlyingPrice(value); }} />
            <Field label="سررسید" value={expiry} onChange={(value) => { invalidateServerSnapshot(); setExpiry(value); }} type="date" />
            <Field label="Bid" value={bid} onChange={(value) => { invalidateServerSnapshot(); setBid(value); }} />
            <Field label="Ask" value={ask} onChange={(value) => { invalidateServerSnapshot(); setAsk(value); }} />
            <Field label="IV" value={impliedVolatility} onChange={(value) => { invalidateServerSnapshot(); setImpliedVolatility(value); }} />
          </>
        )}
      </div>

      {(
        <div className="flex flex-wrap items-center gap-2">
          {assetClass === "option" && (
            <>
              <button type="button" onClick={loadAuthoritativeSnapshot} disabled={snapshotLoading || !symbol.trim()} className="rounded-xl border border-sky-500/40 px-4 py-2 text-xs font-bold text-sky-200 hover:bg-sky-500/10 disabled:opacity-50">
                {snapshotLoading ? "در حال دریافت دادهٔ سرور…" : "بارگذاری snapshot معتبر بازار"}
              </button>
              {serverSnapshot && <span className="text-[10px] text-emerald-300">دادهٔ سرور بارگذاری شد؛ فیلدها امضاشده‌اند.</span>}
              {snapshotError && <span className="text-[10px] text-amber-300">{snapshotError}</span>}
            </>
          )}
          <button
            type="button"
            onClick={generateFromMarket}
            disabled={loading || snapshotLoading || !symbol.trim()}
            className="rounded-xl border border-emerald-500/40 px-4 py-2 text-xs font-bold text-emerald-200 hover:bg-emerald-500/10 disabled:opacity-50"
          >
            {loading ? "در حال ارزیابی بازار…" : "تولید سیگنال از دادهٔ بازار"}
          </button>
        </div>
      )}

      <button onClick={submit} disabled={loading} className="rounded-xl bg-emerald-600 px-4 py-2 text-xs font-bold text-white hover:bg-emerald-500 disabled:opacity-50">
        {loading ? <Loader2 size={14} className="inline animate-spin" /> : "تأیید شرایط و تولید سیگنال"}
      </button>

      {error && <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-300">{error}</div>}
      {result && (
        <div className={`rounded-xl border p-3 ${result.entry_allowed ? "border-emerald-500/30 bg-emerald-500/10" : "border-amber-500/30 bg-amber-500/10"}`}>
          <div className="flex items-center gap-2 text-sm font-bold text-slate-100">
            {result.entry_allowed ? <CheckCircle2 size={16} className="text-emerald-400" /> : <AlertTriangle size={16} className="text-amber-400" />}
            {result.entry_allowed ? `سیگنال ${result.signal === "buy" ? "خرید" : "فروش"} — ورود مجاز` : "ورود مجاز نیست"}
          </div>
          {result.entry_allowed && result.trade_plan && (
            <div className="mt-2 grid grid-cols-3 gap-1.5 text-center text-[10px]">
              <div className="rounded-lg bg-slate-950 p-1.5"><div className="text-slate-500">ورود</div><div className="font-mono text-slate-100" dir="ltr">{result.trade_plan.entry_price ?? "—"}</div></div>
              <div className="rounded-lg bg-slate-950 p-1.5"><div className="text-slate-500">حد ضرر</div><div className="font-mono text-rose-300" dir="ltr">{result.trade_plan.stop_loss_price ?? "—"}</div></div>
              <div className="rounded-lg bg-slate-950 p-1.5"><div className="text-slate-500">حد سود</div><div className="font-mono text-emerald-300" dir="ltr">{result.trade_plan.target1_price ?? "—"}</div></div>
            </div>
          )}
          <p className="mt-2 text-[11px] text-slate-400">دقت تاریخی: {result.validation.accuracy == null ? "فاقد نمونهٔ کافی" : `${(result.validation.accuracy * 100).toFixed(1)}٪`} — نمونه: {result.validation.sample_size}</p>
          {!result.entry_allowed && <ul className="mt-2 space-y-1 text-[11px] text-amber-200">{result.blocked_reasons.map((reason) => <li key={reason}>• {REASONS[reason] ?? reason}</li>)}</ul>}
        </div>
      )}
    </section>
  );
}
