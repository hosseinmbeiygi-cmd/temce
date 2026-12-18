"use client";

import { useEffect, useState } from "react";
import { apiGet } from "@/lib/api";

const DATASETS = [
  ["quote", "قیمت و وضعیت بازار"],
  ["daily", "تاریخچهٔ روزانه"],
  ["intraday", "ریزمعاملات"],
  ["disclosures", "اطلاعیه‌های کدال"],
  ["backtest", "بک‌تست"],
  ["ml", "یادگیری ماشین"],
] as const;

const STATES = {
  fresh: { label: "به‌روز", color: "text-emerald-300" },
  stale: { label: "نیازمند به‌روزرسانی", color: "text-amber-300" },
  unverified: { label: "تأیید نشده", color: "text-gray-400" },
  unavailable: { label: "در دسترس نیست", color: "text-rose-300" },
} as const;
const PAGE_SIZE = 8;
const INTERVAL_MS = 60_000;
const MAX_RETRY_MS = 300_000;

type DatasetKey = (typeof DATASETS)[number][0];
type DatasetState = keyof typeof STATES;
type Dataset = {
  state?: DatasetState;
  as_of?: string | null;
  source?: string | null;
};
interface FocusItem {
  instrument_id?: string | null;
  symbol: string;
  datasets?: Partial<Record<DatasetKey, Dataset>>;
  reason?: string | null;
}
type LoadState =
  | { kind: "loading" | "error" }
  | { kind: "success"; items: FocusItem[] };

function verifiedSource(value: unknown) {
  if (typeof value !== "string") return "منبع تأیید نشده";
  switch (value.toLowerCase()) {
    case "tsetmc": return "TSETMC (اصلی)";
    case "brsapi": return "BrsApi (پشتیبان)";
    case "codal": return "کدال (اصلی)";
    default: return "منبع تأیید نشده";
  }
}

function validTimestamp(value: unknown) {
  if (typeof value !== "string") return null;
  // Date-only values represent a market day, not a UTC midnight timestamp.
  if (/^\d{4}-\d{2}-\d{2}$/.test(value)) {
    const day = new Date(value + "T12:00:00Z");
    if (!Number.isFinite(day.getTime()) || day.toISOString().slice(0, 10) !== value) return null;
    return { iso: value, label: day.toLocaleDateString("fa-IR", { timeZone: "Asia/Tehran" }) };
  }
  // Refuse to guess the zone for timestamps without an offset.
  if (!/T.*(?:Z|[+-]\d{2}:\d{2})$/.test(value)) return null;
  const timestamp = new Date(value);
  if (!Number.isFinite(timestamp.getTime())) return null;
  return { iso: value, label: timestamp.toLocaleString("fa-IR", { timeZone: "Asia/Tehran" }) };
}

function DatasetStatus({ label, value }: { label: string; value?: Dataset }) {
  const timestamp = validTimestamp(value?.as_of);
  const raw = value?.state;
  const state = raw && Object.hasOwn(STATES, raw) && (raw !== "fresh" || timestamp)
    ? STATES[raw]
    : STATES.unverified;
  return (
    <div className="rounded-lg border border-surface-700 p-2">
      <dt className="text-xs text-gray-400">{label}</dt>
      <dd className="mt-1 space-y-1 text-sm">
        <span className={state.color}>{state.label}</span>
        <span className="block text-xs text-gray-400">{verifiedSource(value?.source)}</span>
        {timestamp && (
          <time className="block text-xs text-gray-400" dateTime={timestamp.iso}>
            {timestamp.label}
          </time>
        )}
      </dd>
    </div>
  );
}

export default function FocusCoveragePanel() {
  const [opened, setOpened] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [page, setPage] = useState(0);
  const [load, setLoad] = useState<LoadState>({ kind: "loading" });

  useEffect(() => {
    if (!opened) return;
    let disposed = false;
    let timer: ReturnType<typeof setTimeout>;
    let delay = INTERVAL_MS;
    const run = async () => {
      if (disposed) return;
      if (document.visibilityState === "hidden") {
        timer = setTimeout(run, INTERVAL_MS);
        return;
      }
      try {
        const result = await apiGet<{ data?: { items?: FocusItem[] } }>("/alerts/focus-status");
        const items = result?.data?.items;
        if (!Array.isArray(items) || items.some((item) => typeof item?.symbol !== "string" || !item.symbol.trim())) {
          throw new Error("Invalid focus status envelope");
        }
        if (disposed) return;
        setLoad({ kind: "success", items });
        delay = INTERVAL_MS;
      } catch {
        if (disposed) return;
        // A failed refresh cannot leave a previous "fresh" label visible.
        setLoad({ kind: "error" });
        delay = Math.min(delay * 2, MAX_RETRY_MS);
      }
      timer = setTimeout(run, delay);
    };
    void run();
    return () => { disposed = true; clearTimeout(timer); };
  }, [attempt, opened]);

  const items = load.kind === "success" ? load.items : [];
  const pageCount = Math.max(1, Math.ceil(items.length / PAGE_SIZE));
  const visiblePage = Math.min(page, pageCount - 1);

  return (
    <section className="glass-card p-4" aria-labelledby="focus-coverage-title">
      <h2 id="focus-coverage-title" className="text-sm font-semibold">پوشش دادهٔ نمادهای اولویت‌دار</h2>
      <p className="my-2 text-xs text-gray-400">
        منبع و زمان آخرین دادهٔ ثبت‌شده برای نمادهای فعالِ هشدار. این نما به‌تنهایی نشان نمی‌دهد که داده لحظه‌ای است.
      </p>
      <button
        type="button"
        aria-expanded={opened}
        aria-controls="focus-coverage-body"
        className="rounded-lg border border-surface-700 px-3 py-1 text-xs text-sky-300"
        onClick={() => {
          if (!opened) setLoad({ kind: "loading" });
          setOpened(!opened);
        }}
      >
        {opened ? "بستن وضعیت به‌روزرسانی" : "نمایش وضعیت به‌روزرسانی"}
      </button>
      <div id="focus-coverage-body" hidden={!opened}>
        {opened && (
          <div className="mt-3 space-y-3">
            {load.kind === "loading" && <p role="status" className="text-xs text-gray-400">در حال بررسی پوشش…</p>}
            {load.kind === "error" && (
              <div className="flex flex-wrap items-center gap-3">
                <p role="status" className="text-sm text-amber-300">وضعیت به‌روزرسانی تأیید نشد.</p>
                <button type="button" className="text-xs text-sky-300 underline" onClick={() => {
                  setLoad({ kind: "loading" });
                  setAttempt((value) => value + 1);
                }}>تلاش دوباره</button>
              </div>
            )}
            {load.kind === "success" && items.length === 0 && (
              <p className="text-sm text-gray-400">نماد فعالی برای پایش اولویت‌دار گزارش نشده است.</p>
            )}
            {items.slice(visiblePage * PAGE_SIZE, (visiblePage + 1) * PAGE_SIZE).map((item, index) => {
              // Instrument identifiers must stay strings; do not coerce float-like numbers.
              const id = typeof item.instrument_id === "string" && /^[1-9]\d{0,18}$/.test(item.instrument_id)
                ? item.instrument_id
                : null;
              return (
                <article className="rounded-xl border border-surface-700 p-3" key={id ?? `${item.symbol}:${visiblePage}:${index}`}>
                  <h3 className="text-sm font-semibold">{item.symbol}</h3>
                  {id ? (
                    <p className="text-xs text-gray-400">شناسهٔ رسمی: <bdi dir="ltr">{id}</bdi></p>
                  ) : <p className="text-xs text-amber-300">شناسهٔ رسمی تأیید نشده</p>}
                  {typeof item.reason === "string" && item.reason && <p className="mt-1 text-xs text-amber-300">{item.reason}</p>}
                  <dl className="mt-2 grid grid-cols-2 gap-2 lg:grid-cols-3 xl:grid-cols-6">
                    {DATASETS.map(([key, label]) => <DatasetStatus key={key} label={label} value={id ? item.datasets?.[key] : undefined} />)}
                  </dl>
                </article>
              );
            })}
            {pageCount > 1 && (
              <div className="flex items-center gap-3 text-xs">
                <button type="button" disabled={visiblePage === 0} onClick={() => setPage(visiblePage - 1)}
                  className="text-sky-300 disabled:text-gray-500">صفحهٔ قبل</button>
                <span className="text-gray-400">{visiblePage + 1} / {pageCount}</span>
                <button type="button" disabled={visiblePage === pageCount - 1} onClick={() => setPage(visiblePage + 1)}
                  className="text-sky-300 disabled:text-gray-500">صفحهٔ بعد</button>
              </div>
            )}
          </div>
        )}
      </div>
    </section>
  );
}

