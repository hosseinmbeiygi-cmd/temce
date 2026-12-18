"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiGet, apiPost } from "@/lib/api";

const endpoint = "/data-admin/tsetmc-intraday";
const key = ["data-admin", "tsetmc-intraday"];
const fa = new Intl.NumberFormat("fa-IR");
const labels: Record<string, string> = {
  disabled: "دریافت مستقیم در این نصب فعال نیست.",
  ready: "آمادهٔ شروع",
  starting: "در حال راه‌اندازی",
  running: "در حال دریافت مستقیم",
  interrupted: "متوقف شده؛ ادامه از صف موجود ممکن است.",
  complete: "دریافت تکمیل شده",
  incomplete: "اجرا پایان یافته، اما بعضی روزها یا نمادها کامل نیستند.",
  disk_reserve: "فضای آزاد به آستانهٔ ایمنی رسیده است.",
  database_blocked: "ثبت ریزمعاملات به سقف پردازش پایگاه رسیده؛ اجرای دوباره از اینجا متوقف است.",
  provider_blocked: "منبع رسمی دسترسی را محدود کرده است؛ دریافت دوباره از اینجا ممکن نیست.",
};

type Status = {
  enabled: boolean;
  state: string;
  anchor?: string;
  sessions?: number;
  priority_symbols?: number;
  free_bytes?: number;
  reserve_bytes?: number;
  queue_at_start?: number | null;
  last_event_utc?: string | null;
  last_insert?: { symbol: string; day: string; rows: number } | null;
};
type Envelope = { data: Status };


type PublicEndpoint = {
  id: string;
  family: string;
  method: string;
  host: string;
  path_template: string;
  query_parameters?: [string, string][];
  evidence: string;
  archive_support: string;
  ingestion_support: string;
};
type PublicCatalog = { endpoints: PublicEndpoint[] };

const ingestionLabels: Record<string, string> = {
  verified_history_pipeline: "ورود تاریخچه آزموده شده",
  intraday_write_blocked: "ثبت ریزمعاملات در پایگاه متوقف است",
  observed_snapshot_adapter: "رابط دریافت موجود است",
};

function PublicCatalogSection() {
  const catalog = useQuery({
    queryKey: ["data-admin", "tsetmc-public-catalog"],
    queryFn: () => apiGet<{ data: PublicCatalog }>("/data-admin/tsetmc-public-catalog").then((r) => r.data),
    staleTime: 300000,
  });
  const rows = catalog.data?.endpoints ?? [];

  return (
    <details className="space-y-3 rounded-lg border border-surface-700 p-3">
      <summary className="cursor-pointer text-sm font-semibold">
        فهرست مسیرهای عمومی TSETMC{catalog.data ? ` (${fa.format(rows.length)})` : ""}
      </summary>
      <p className="text-sm text-surface-400">
        این فهرست مسیرهای شناخته‌شدهٔ برنامه است، نه فهرست کامل رسمی یا وضعیت لحظه‌ای دریافت. نمونهٔ تأییدشده به معنای کامل‌بودن آرشیو نیست.
      </p>
      {catalog.isPending && <p className="text-sm">در حال بارگیری فهرست.</p>}
      {catalog.isError && <p role="alert" className="text-sm">فهرست مسیرها بارگیری نشد.</p>}
      <ul className="space-y-2 text-sm">
        {rows.map((row) => (
          <li key={row.id} className="rounded border border-surface-700 p-2">
            <span className="font-semibold"><bdi>{row.family}</bdi></span>
            <code dir="ltr" className="block break-all">
              {row.method} {row.host}{row.path_template}
              {row.query_parameters?.length ? "?" + new URLSearchParams(row.query_parameters).toString() : ""}
            </code>
            <span className="text-surface-400">
              {row.evidence === "observed_representative" ? "نمونه تأیید شده" : "مسیر موجود؛ پاسخ تأیید نشده"}
              {" · "}
              {row.archive_support === "known_pipeline" ? "مسیر آرشیو موجود" : "آرشیو تأیید نشده"}
              {" · "}
              {ingestionLabels[row.ingestion_support] ?? "ثبت در پایگاه تأیید نشده"}
            </span>
          </li>
        ))}
      </ul>
    </details>
  );
}
export default function DirectTsetmcPanel() {
  const client = useQueryClient();
  const info = useQuery({
    queryKey: key,
    queryFn: () => apiGet<Envelope>(endpoint).then((r) => r.data),
    refetchInterval: (q) => q.state.data?.enabled ? 15000 : false,
  });
  const start = useMutation({
    mutationFn: () => apiPost<Envelope>(endpoint + "/start"),
    onSuccess: (r) => client.setQueryData(key, r.data),
    onSettled: () => client.invalidateQueries({ queryKey: key }),
  });
  const data = info.data;
  const canStart = data?.enabled && ["ready", "interrupted", "incomplete"].includes(data.state);
  return (
    <section aria-labelledby="tsetmc-direct-title" className="glass-card space-y-4 p-5">
      <h2 id="tsetmc-direct-title" className="text-lg font-semibold">دریافت مستقیم ریزمعاملات TSETMC</h2>
      <p className="text-sm text-surface-400">بدون کلید BRSAPI و در کنار آن. داده پس از تطبیق تعداد و حجم با آمار رسمی، به مخزن مشترک برنامه اضافه می‌شود. روزهای دارای داده دوباره دریافت نمی‌شوند.</p>
      <p role="status">{info.isPending ? "در حال بررسی وضعیت…" : labels[data?.state ?? ""] ?? "وضعیت در دسترس نیست."}</p>
      {info.isError && <p role="alert">خواندن وضعیت دریافت ممکن نشد.</p>}
      {data?.enabled && <>
        <p className="text-sm">تا {fa.format(data.sessions ?? 1000)} جلسه منتهی به <bdi>{data.anchor}</bdi>؛ ابتدا {fa.format(data.priority_symbols ?? 50)} نماد پرمعامله.</p>
        {typeof data.free_bytes === "number" && <p className="text-sm">فضای آزاد: {fa.format(Math.floor(data.free_bytes / 2 ** 30))} گیبی‌بایت؛ ذخیرهٔ ایمنی: {fa.format((data.reserve_bytes ?? 0) / 2 ** 30)} گیبی‌بایت.</p>}
        {typeof data.queue_at_start === "number" && <p className="text-sm">اندازهٔ صف در شروع مرحلهٔ دریافت: {fa.format(data.queue_at_start)} نماد–روز</p>}
        {data.last_insert && <p className="text-sm">آخرین بستهٔ ثبت‌شده: {data.last_insert.symbol}، <bdi>{data.last_insert.day}</bdi>، {fa.format(data.last_insert.rows)} ریزمعامله</p>}
        <button type="button" disabled={!canStart || start.isPending} onClick={() => start.mutate()} className="rounded-lg bg-primary-600 px-4 py-2 text-sm text-white disabled:opacity-50">
          شروع / ادامهٔ دریافت مستقیم
        </button>
        {start.isError && <p role="alert" className="text-sm">شروع درخواست تأیید نشد؛ وضعیت به‌روزرسانی شد.</p>}
      </>}
      <PublicCatalogSection />
    </section>
  );
}
