"use client";

import { use } from "react";
import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import AppLayout from "@/components/layout/AppLayout";
import { AuditBadge } from "@/components/AuditBadge";
import Skeleton from "@/components/Skeleton";
import { apiGet } from "@/lib/api";
import { getApiErrorStatus } from "@/lib/api-errors";
import { codalFilingDetailHref, isExactCodalFilingId, officialFilingLink } from "@/lib/codal-identity";
import { formatDateShamsi, formatTime } from "@/lib/dates";

// ------ Types ----------------------------------------------------------------------------------------------------------

interface CodalAttachment {
  id: number;
  announcement_id: number;
  symbol: string | null;
  code: string | null;
  attachment_type: string;
  source_url: string;
  storage_type: string;
  status: string;
  file_size: number | null;
  mime_type: string | null;
  storage_path: string | null;
  downloaded_at: string | null;
  created_at: string;
}

interface CodalAnnouncement {
  id: string;
  source: "local" | "legacy";
  symbol: string;
  company_name: string;
  title: string;
  code: string;
  date_title: string;
  date_send: string;
  time_send: string;
  date_publish: string;
  time_publish: string;
  link: string;
  link_pdf: string;
  link_excel: string;
  link_attachment: string;
  audit_status: string;
  summary: string;
  fetched_at: string;
  created_at: string;
}

// ------ Helpers --------------------------------------------------------------------------------------------------------

function formatFileSize(bytes: number | null): string {
  if (!bytes || bytes === 0) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function getAttachmentIcon(type: string): string {
  switch (type) {
    case "pdf": return "📄";
    case "excel": return "📊";
    case "html": return "🌐";
    case "attachment": return "📎";
    default: return "📁";
  }
}

function getStatusBadge(status: string) {
  switch (status) {
    case "done": return <span className="text-[10px] bg-accent-emerald/15 text-accent-emerald px-1.5 py-0.5 rounded-full">✓ دانلود شده</span>;
    case "downloading": return <span className="text-[10px] bg-accent-amber/15 text-accent-amber px-1.5 py-0.5 rounded-full animate-pulse">⏳ در حال دانلود</span>;
    case "pending": return <span className="text-[10px] bg-surface-600/30 text-surface-400 px-1.5 py-0.5 rounded-full">⏳ در انتظار</span>;
    case "error": return <span className="text-[10px] bg-accent-rose/15 text-accent-rose px-1.5 py-0.5 rounded-full">❌ خطا</span>;
    default: return <span className="text-[10px] bg-surface-600/30 text-surface-400 px-1.5 py-0.5 rounded-full">{status}</span>;
  }
}

// ------ Detail Page ----------------------------------------------------------------------------------------------------

export default function CodalDetailPage({
  params, searchParams,
}: {
  params: Promise<{ id: string }>;
  searchParams: Promise<{ source?: string | string[] }>;
}) {
  const { id } = use(params);
  const { source } = use(searchParams);
  const mode = source ?? "auto";
  const valid = isExactCodalFilingId(id) && (mode === "auto" || mode === "local" || mode === "legacy");
  const { data: announcement, isLoading, error, isFetching, refetch } = useQuery({
    queryKey: ["codal-detail", id, mode],
    enabled: valid,
    retry: false,
    queryFn: async () => {
      const query = new URLSearchParams({ id, source: typeof mode === "string" ? mode : "" });
      const res = await apiGet<{ success: boolean; data?: CodalAnnouncement }>(`/codal/filings/detail?${query}`);
      const row = res?.data;
      if (!res?.success || !row || row.id !== id || !["local", "legacy"].includes(row.source)
          || (mode !== "auto" && row.source !== mode)) throw new Error("Unexpected exact Codal filing");
      return {
        ...row,
        link: officialFilingLink(row.link),
        link_pdf: officialFilingLink(row.link_pdf),
        link_excel: officialFilingLink(row.link_excel),
        link_attachment: officialFilingLink(row.link_attachment) || officialFilingLink(row.link),
      };
    },
  });

  // Only a verified legacy parent ID belongs to the legacy attachments table.
  const attachmentId = announcement?.source === "legacy" && /^[1-9][0-9]*$/.test(announcement.id)
    && Number.isSafeInteger(Number(announcement.id)) ? announcement.id : null;
  const { data: attachments } = useQuery({
    queryKey: ["codal-legacy-attachments", attachmentId],
    enabled: attachmentId !== null,
    queryFn: async () => {
      if (attachmentId === null) return [];
      const res = await apiGet<{ success: boolean; data: CodalAttachment[] }>(
        `/codal/announcements/${encodeURIComponent(attachmentId)}/attachments`
      );
      return res?.success && Array.isArray(res.data)
        ? res.data.filter((row) => String(row.announcement_id) === attachmentId)
        : [];
    },
  });

  // ------ Loading state -----------------------------------------------------------------------------------------------
  if (isLoading) {
    return (
      <AppLayout title="اطلاعیه کدال" subtitle="در حال بارگذاری...">
        <div className="max-w-4xl mx-auto space-y-4">
          <Skeleton className="h-8 w-48 rounded-lg" />
          <Skeleton className="h-6 w-64 rounded-lg" />
          <Skeleton className="h-32 w-full rounded-xl" />
          <Skeleton className="h-48 w-full rounded-xl" />
        </div>
      </AppLayout>
    );
  }

  if (error || !announcement || !valid) {
    const status = getApiErrorStatus(error);
    const missing = status === 404;
    const ambiguous = status === 409;
    const invalid = !valid || status === 422;
    const symbolBookmark = missing && mode === "auto" && /^[\p{L}\p{N}\u200c]{1,35}$/u.test(id)
      && /\p{L}/u.test(id);
    const localChoice = ambiguous ? codalFilingDetailHref(id, "local") : null;
    const legacyChoice = ambiguous ? codalFilingDetailHref(id, "legacy") : null;
    return (
      <AppLayout title="اطلاعیه کدال">
        <div className="glass-card mx-auto max-w-4xl space-y-3 p-6 text-center">
          <p role="alert">{missing
            ? "اطلاعیه‌ای با این شناسه پیدا نشد."
            : ambiguous
              ? "این شناسه در دو آرشیو وجود دارد؛ منبع را انتخاب کنید."
              : invalid
                ? "شناسه یا منبع اطلاعیه معتبر نیست."
                : "دریافت اطلاعیه ناموفق بود."}</p>
          <div className="flex flex-wrap justify-center gap-4">
            {symbolBookmark && <Link href={`/codal/analysis/${encodeURIComponent(id)}`}>رفتن به تحلیل نماد</Link>}
            {localChoice && <Link href={localChoice}>اطلاعیهٔ آرشیو محلی</Link>}
            {legacyChoice && <Link href={legacyChoice}>اطلاعیهٔ آرشیو قدیمی</Link>}
            {!missing && !ambiguous && !invalid && (
              <button type="button" onClick={() => void refetch()} disabled={isFetching}>تلاش دوباره</button>
            )}
            <Link href="/codal">بازگشت به فهرست کدال</Link>
          </div>
        </div>
      </AppLayout>
    );
  }

  const auditStatus = announcement.audit_status;

  // ------ Render -----------------------------------------------------------------------------------------------------
  return (
    <AppLayout
      title={`${announcement.symbol || ""} — اطلاعیه کدال`}
      subtitle={announcement.title || "جزئیات اطلاعیه"}
    >
      <div className="max-w-4xl mx-auto space-y-5">

        {/* Back button */}
        <Link
          href="/codal"
          className="inline-flex items-center gap-1 text-sm text-surface-400 hover:text-surface-200 transition-colors"
        >
          → بازگشت به لیست اطلاعیه‌ها
        </Link>

        {/* ------ Main Card -------------------------------------------------------------------------------------------- */}
        <div className="glass-card p-6 space-y-5">
          {/* Header */}
          <div className="flex items-start justify-between gap-4">
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2 mb-2">
                <Link
                  href={`/symbol/${encodeURIComponent(announcement.symbol)}`}
                  className="text-sm font-bold bg-primary-600/15 text-primary-300 px-2.5 py-1 rounded-md hover:bg-primary-600/25 transition-colors"
                >
                  {announcement.symbol || "—"}
                </Link>
                <span className="text-sm text-surface-400 truncate">
                  {announcement.company_name || ""}
                </span>
                <AuditBadge status={auditStatus} />
              </div>
              <h1 className="text-xl font-bold text-surface-100 leading-relaxed">
                {announcement.title || "بدون عنوان"}
              </h1>
            </div>
          </div>

          {/* Metadata grid */}
          <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
            <div className="bg-surface-800/50 rounded-xl p-3">
              <p className="text-[10px] text-surface-500 mb-1">تاریخ انتشار</p>
              <p className="text-sm font-semibold text-surface-200 font-mono">
                {formatDateShamsi(announcement.date_publish)}
              </p>
            </div>
            <div className="bg-surface-800/50 rounded-xl p-3">
              <p className="text-[10px] text-surface-500 mb-1">ساعت انتشار</p>
              <p className="text-sm font-semibold text-surface-200 font-mono">
                {announcement.time_publish ? formatTime(announcement.time_publish) : "—"}
              </p>
            </div>
            <div className="bg-surface-800/50 rounded-xl p-3">
              <p className="text-[10px] text-surface-500 mb-1">کد پیگیری</p>
              <p className="text-sm font-semibold text-surface-200 font-mono" dir="ltr">
                {announcement.code || "—"}
              </p>
            </div>
            <div className="bg-surface-800/50 rounded-xl p-3">
              <p className="text-[10px] text-surface-500 mb-1">وضعیت حسابرسی</p>
              <p className="text-sm font-semibold">
                {auditStatus === "audited"
                  ? <span className="text-accent-emerald">✓ حسابرسی شده</span>
                  : auditStatus === "unaudited"
                    ? <span className="text-accent-amber">! حسابرسی نشده</span>
                    : <span className="text-surface-400">نامشخص</span>
                }
              </p>
            </div>
          </div>

          {/* Summary */}
          {announcement.summary && (
            <div className="bg-surface-800/30 rounded-xl p-4">
              <p className="text-[11px] text-surface-500 mb-2">خلاصه اطلاعیه</p>
              <p className="text-sm text-surface-300 leading-relaxed whitespace-pre-wrap">
                {announcement.summary}
              </p>
            </div>
          )}
        </div>

        {/* ------ Download Links --------------------------------------------------------------------------------------- */}
        <div className="glass-card p-6 space-y-4">
          <h2 className="text-lg font-semibold text-surface-100">📥 فایل‌های قابل دانلود</h2>

          {(announcement.link_pdf || announcement.link_excel || announcement.link_attachment) ? (
            <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
              {announcement.link_pdf && (
                <a
                  href={announcement.link_pdf}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="flex items-center gap-3 bg-surface-800/50 hover:bg-surface-800 rounded-xl p-4 transition-colors group"
                >
                  <span className="text-2xl group-hover:scale-110 transition-transform">📄</span>
                  <div>
                    <p className="text-sm font-medium text-surface-200">PDF</p>
                    <p className="text-[10px] text-surface-500">گزارش اصلی</p>
                  </div>
                </a>
              )}
              {announcement.link_excel && (
                <a
                  href={announcement.link_excel}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="flex items-center gap-3 bg-surface-800/50 hover:bg-surface-800 rounded-xl p-4 transition-colors group"
                >
                  <span className="text-2xl group-hover:scale-110 transition-transform">📊</span>
                  <div>
                    <p className="text-sm font-medium text-surface-200">Excel</p>
                    <p className="text-[10px] text-surface-500">داده‌های مالی</p>
                  </div>
                </a>
              )}
              {announcement.link_attachment && (
                <a
                  href={announcement.link_attachment}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="flex items-center gap-3 bg-surface-800/50 hover:bg-surface-800 rounded-xl p-4 transition-colors group"
                >
                  <span className="text-2xl group-hover:scale-110 transition-transform">📎</span>
                  <div>
                    <p className="text-sm font-medium text-surface-200">پیوست</p>
                    <p className="text-[10px] text-surface-500">فایل ضمیمه</p>
                  </div>
                </a>
              )}
            </div>
          ) : (
            <p className="text-sm text-surface-500 text-center py-4">هیچ فایل قابل دانلودی برای این اطلاعیه موجود نیست</p>
          )}

          {/* Note about download */}
          <p className="text-[10px] text-surface-600 text-center">
            {announcement.link_pdf || announcement.link_excel || announcement.link_attachment
              ? "💡 لینک‌های دانلود از سامانه کدال (codal.ir) — در صورت نیاز از فیلترشکن استفاده کنید"
               : "پیوند رسمی تأییدشده‌ای برای این اطلاعیه ثبت نشده است."}
          </p>
        </div>

        {/* ------ Processed Attachments (from CodalAttachmentDownloadService) ------------------------------------------ */}
        {attachments && attachments.length > 0 && (
          <div className="glass-card p-6 space-y-4">
            <h2 className="text-lg font-semibold text-surface-100">📦 پیوست‌های پردازش‌شده</h2>
            <div className="overflow-hidden rounded-xl border border-surface-700/50">
              <table className="w-full text-xs">
                <thead>
                  <tr className="bg-surface-800/80 text-surface-500">
                    <th className="py-2.5 px-3 text-right font-medium">نوع</th>
                    <th className="py-2.5 px-3 text-right font-medium">نام فایل</th>
                    <th className="py-2.5 px-3 text-right font-medium">وضعیت</th>
                    <th className="py-2.5 px-3 text-right font-medium">اندازه</th>
                    <th className="py-2.5 px-3 text-right font-medium">تاریخ دانلود</th>
                  </tr>
                </thead>
                <tbody>
                  {attachments.map((att) => (
                    <tr key={att.id} className="border-t border-surface-700/50 hover:bg-surface-800/30 transition-colors">
                      <td className="py-2.5 px-3">
                        <span className="flex items-center gap-1.5">
                          {getAttachmentIcon(att.attachment_type)}
                          <span className="text-surface-300 font-medium uppercase">{att.attachment_type}</span>
                        </span>
                      </td>
                      <td className="py-2.5 px-3">
                        <span className="text-surface-400 font-mono text-[10px]">
                          {att.storage_path?.split(/[/\\]/).pop() || (officialFilingLink(att.source_url).split("/").pop() || "-")}
                        </span>
                      </td>
                      <td className="py-2.5 px-3">{getStatusBadge(att.status)}</td>
                      <td className="py-2.5 px-3 text-surface-400 font-mono">{formatFileSize(att.file_size)}</td>
                      <td className="py-2.5 px-3 text-surface-400">
                        {att.downloaded_at ? formatDateShamsi(att.downloaded_at) : "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {/* ------ Raw Announcement Data (expandable technical details) ------------------------------------------------- */}
        <details className="glass-card p-4">
          <summary className="cursor-pointer text-sm font-medium text-surface-400 hover:text-surface-200 transition-colors">
            🔧 اطلاعات فنی (JSON خام)
          </summary>
          <pre className="mt-3 text-[10px] text-surface-500 font-mono overflow-auto max-h-80 bg-surface-900/50 rounded-lg p-4" dir="ltr">
            {JSON.stringify(announcement, null, 2)}
          </pre>
        </details>

        {/* Quick links */}
        <div className="flex flex-wrap gap-2 text-xs">
          <Link href={`/symbol/${encodeURIComponent(announcement.symbol)}`} className="text-surface-500 hover:text-surface-200 transition-colors px-2 py-1">
            ← تحلیل نماد {announcement.symbol}
          </Link>
          <Link href="/codal" className="text-surface-500 hover:text-surface-200 transition-colors px-2 py-1">
            ← لیست اطلاعیه‌ها
          </Link>
        </div>
      </div>
    </AppLayout>
  );
}
