"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import AppLayout from "@/components/layout/AppLayout";
import Skeleton from "@/components/Skeleton";
import { apiGet } from "@/lib/api";
import { formatDateShamsi, formatTime } from "@/lib/dates";
import Link from "next/link";

// ------ Types ------------------------------------------------------------------------------------------------------------------------------------------------

interface CodalAnnouncement {
  id?: number;
  tracing_no?: string;
  symbol: string | null;
  company_name: string | null;
  title: string | null;
  code: string | null;
  date_publish: string | null;
  time_publish: string | null;
  date_title: string | null;
  date_send: string | null;
  time_send: string | null;
  link: string | null;
  link_pdf: string | null;
  link_excel: string | null;
  link_attachment: string | null;
  ins_id: string | null;
  instrument_id: string | null;
  instrument_symbol: string | null;
  fetched_at: string | null;
  created_at: string | null;
}

interface PaginatedResult<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
}

interface LazyResponse {
  symbol: string;
  announcements: CodalAnnouncement[];
  count: number;
  stored: number;
  page: number;
  count_page: number;
  count_announcement: number;
  out_of_range: boolean;
  account: { usage_today?: number; usage_today_limit?: number; usage_5min?: number; usage_5min_limit?: number };
  ins_id: string | null;
  instrument_id: string | null;
}

// ------ Components ---------------------------------------------------------------------------------------------------------------------------------

function officialCodalUrl(raw: string | null): string | undefined {
  if (!raw) return undefined;
  try {
    const url = new URL(raw);
    const hosts = ["codal.ir", "www.codal.ir", "excel.codal.ir"];
    if (url.protocol === "https:" && hosts.includes(url.hostname) &&
        !url.username && !url.password && !url.port) return url.href;
  } catch { /* a missing or invalid optional URL is not a download */ }
  return undefined;
}

function AnnouncementCard({ item }: { item: CodalAnnouncement }) {
  const pdf = officialCodalUrl(item.link_pdf);
  const excel = officialCodalUrl(item.link_excel);
  const report = officialCodalUrl(item.link);
  const attachment = officialCodalUrl(item.link_attachment);
  const hasInstrument = !!item.instrument_symbol;
  const hasInsId = !!item.ins_id;

  return (
    <div className="glass-card p-4 hover:bg-surface-800/50 transition-colors">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          {/* Symbol + Instrument badge */}
          <div className="flex items-center gap-2 mb-1.5">
            <Link
              href={`/symbol/${item.symbol ?? ''}`}
              className="text-xs font-bold bg-primary-600/15 text-primary-300 px-2 py-0.5 rounded-md hover:bg-primary-600/25 transition-colors"
            >
              {item.symbol || "\u2014"}
            </Link>
            {hasInstrument && (
              <span className="text-xs bg-accent-emerald/10 text-accent-emerald px-2 py-0.5 rounded-md">
                {item.instrument_symbol}
              </span>
            )}
            {hasInsId && (
              <span className="text-[10px] text-surface-500 font-mono">
                ID: {item.ins_id}
              </span>
            )}
            {item.company_name && (
              <span className="text-xs text-surface-400 truncate">
                {item.company_name}
              </span>
            )}
          </div>

          {/* Title */}
          <h3 className="text-sm font-medium text-surface-100 leading-relaxed line-clamp-2">
            {item.title || "\u0628\u062F\u0648\u0646 \u0639\u0646\u0648\u0627\u0646"}
          </h3>

          {/* Date + Time */}
          <div className="flex items-center gap-3 mt-2 text-xs text-surface-500">
            {item.date_publish && <span>Published: {formatDateShamsi(item.date_publish)} {item.time_publish && formatTime(item.time_publish)}</span>}
            {item.date_send && <span>Sent: {formatDateShamsi(item.date_send)} {item.time_send && formatTime(item.time_send)}</span>}
            {item.date_title && <span>Title date: {formatDateShamsi(item.date_title)}</span>}
            {item.instrument_id && (
              <span className="font-mono text-[10px]">
                instr: {item.instrument_id.substring(0, 8)}...
              </span>
            )}
          </div>
        </div>

        {/* Action buttons */}
        <div className="flex flex-col gap-1.5 shrink-0">
          {pdf && (
            <a
              href={pdf}
              target="_blank"
              rel="noopener noreferrer"
              className="text-xs bg-accent-rose/10 text-accent-rose px-2.5 py-1 rounded-lg hover:bg-accent-rose/20 transition-colors text-center whitespace-nowrap"
            >
              PDF
            </a>
          )}
          {excel && (
            <a
              href={excel}
              target="_blank"
              rel="noopener noreferrer"
              className="text-xs bg-accent-emerald/10 text-accent-emerald px-2.5 py-1 rounded-lg hover:bg-accent-emerald/20 transition-colors text-center whitespace-nowrap"
            >
              Excel
            </a>
          )}
          {report && (
            <a
              href={report}
              target="_blank"
              rel="noopener noreferrer"
              className="text-xs bg-primary-600/10 text-primary-300 px-2.5 py-1 rounded-lg hover:bg-primary-600/20 transition-colors text-center whitespace-nowrap"
            >
              \u0645\u0634\u0627\u0647\u062F\u0647
            </a>
          )}
          {attachment && (
            <a href={attachment} target="_blank" rel="noopener noreferrer"
              className="text-xs bg-surface-700 rounded-md px-2.5 py-1 text-center">Attachments</a>
          )}
        </div>
      </div>

      {/* Instrument ID row */}
      {hasInstrument && item.instrument_id && (
        <div className="mt-2 pt-2 border-t border-surface-700/50 flex gap-2 text-[10px] text-surface-500 font-mono">
          <span>ins_id: {item.ins_id || "\u2014"}</span>
          <span>instrument_id: {item.instrument_id}</span>
        </div>
      )}
    </div>
  );
}

function AnnouncementSkeleton() {
  return (
    <div className="glass-card p-4">
      <div className="flex gap-2 mb-2">
        <Skeleton className="h-5 w-16 rounded-md" />
        <Skeleton className="h-5 w-24 rounded-md" />
      </div>
      <Skeleton className="h-4 w-full mb-2 rounded" />
      <Skeleton className="h-4 w-3/4 rounded" />
      <div className="flex gap-3 mt-2">
        <Skeleton className="h-3 w-24 rounded" />
        <Skeleton className="h-3 w-16 rounded" />
      </div>
    </div>
  );
}

// ------ Stats Card ---------------------------------------------------------------------------------------------------------------------------------

function StatsCard({
  icon,
  label,
  value,
}: {
  icon: string;
  label: string;
  value: string | number;
}) {
  return (
    <div className="glass-card p-3 flex items-center gap-3">
      <span className="text-xl">{icon}</span>
      <div>
        <div className="text-xs text-surface-500">{label}</div>
        <div className="text-lg font-bold text-surface-100">{value}</div>
      </div>
    </div>
  );
}

// ------ Page ---------------------------------------------------------------------------------------------------------------------------------------------------

export default function BrsapiCodalPage() {
  const [symbol, setSymbol] = useState("");
  const [instrumentId, setInstrumentId] = useState("");
  const [dateStart, setDateStart] = useState("");
  const [dateEnd, setDateEnd] = useState("");
  const [page, setPage] = useState(1);
  const [isFetching, setIsFetching] = useState(false);
  const [fetchMessage, setFetchMessage] = useState<string | null>(null);

  const [company, setCompany] = useState("");
  const [title, setTitle] = useState("");
  const [dateField, setDateField] = useState("date_send");
  const [providerResult, setProviderResult] = useState<LazyResponse | null>(null);
  const [activeProviderQuery, setActiveProviderQuery] = useState("");

  const doLazyFetch = async (pageNumber: number, savedQuery?: string) => {
    if (isFetching) return;
    setIsFetching(true);
    setFetchMessage(null);
    setProviderResult(null);
    const params = new URLSearchParams(savedQuery);
    if (!savedQuery) {
      if (symbol.trim()) params.set("l18", symbol.trim());
      if (company.trim()) params.set("l30", company.trim());
      if (title.trim()) params.set("title", title.trim());
      if (dateStart.trim()) params.set("date_start", dateStart.trim());
      if (dateEnd.trim()) params.set("date_end", dateEnd.trim());
      params.set("date_field", dateField);
      setActiveProviderQuery(params.toString());
    }
    params.set("page", String(pageNumber));
    try {
      const res = await apiGet<{
        success: boolean; data?: LazyResponse; error?: { message?: string };
      }>("/brsapi/codal-announcements/provider-search?" + params.toString());
      if (res?.success && res.data) {
        const d = res.data;
        setProviderResult(d);
        setFetchMessage(d.out_of_range ? "This page is outside the result range." :
          d.count_announcement === 0 ? "No matching announcements." :
          d.count + " notices on this page; " + d.stored + " added to the database.");
      } else {
        setFetchMessage(res?.error?.message || "Codal request failed.");
      }
    } catch {
      setFetchMessage("Could not reach the Codal service.");
    } finally {
      setIsFetching(false);
    }
  };

  // Query DB
  const queryKey = ["brsapi-codal-db", symbol, instrumentId, dateStart, dateEnd, page];

  const { data, isLoading, isError, refetch } = useQuery({
    queryKey,
    queryFn: async () => {
      const params = new URLSearchParams();
      params.set("page", String(page));
      params.set("page_size", "50");
      if (symbol.trim()) params.set("symbol", symbol.trim());
      if (instrumentId.trim()) params.set("instrument_id", instrumentId.trim());
      if (dateStart) params.set("date_start", dateStart);
      if (dateEnd) params.set("date_end", dateEnd);

      const res = await apiGet<{ success: boolean; data: PaginatedResult<CodalAnnouncement> }>(
        `/brsapi/codal-announcements?${params.toString()}`
      );
      return res?.data ?? { items: [], total: 0, page: 1, page_size: 50, total_pages: 0 };
    },
    placeholderData: (prev) => prev,
    refetchInterval: 60_000,
  });

  const announcements = data?.items ?? [];
  const total = data?.total ?? 0;
  const totalPages = Math.max(1, data?.total_pages ?? 1);

  // Stats
  const withInsId = announcements.filter((a) => a.ins_id).length;
  const withInstrumentId = announcements.filter((a) => a.instrument_id).length;
  const withPdf = announcements.filter((a) => a.link_pdf).length;

  const handleSearch = () => {
    setPage(1);
  };

  const handleLazyFetch = async () => {
    await doLazyFetch(1);
    // After lazy fetch, re-query DB
    setPage(1);
    refetch();
  };

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Enter") handleSearch();
  };

  return (
    <AppLayout
      title="Codal Announcements"
      subtitle="BrsApi codal announcements \u2014 lazy per-symbol fetch"
    >
      <div className="max-w-5xl mx-auto space-y-5">

        {/* ------ Header --------------------------------------------------------------------------------------------------------- */}
        <div>
          <h1 className="text-2xl font-bold text-surface-100">Codal Announcements</h1>
          <p className="text-sm text-surface-500 mt-1">
            Fetch announcements per-symbol from BrsApi on demand, stored in DB for fast reuse.
          </p>
        </div>

        {/* ------ Stats ------------------------------------------------------------------------------------------------------------------ */}
        {!isLoading && announcements.length > 0 && (
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            <StatsCard icon="📋" label="Total" value={total.toLocaleString("en-US")} />
            <StatsCard icon="🔍" label="With ins_id" value={withInsId} />
            <StatsCard icon="🔗" label="With instrument_id" value={withInstrumentId} />
            <StatsCard icon="📄" label="Has PDF" value={withPdf} />
          </div>
        )}

        {/* ------ Filters ------------------------------------------------------------------------------------------------------ */}
        <div className="glass-card p-4">
          <div className="flex flex-wrap items-end gap-3">
            {/* Symbol */}
            <div className="flex-1 min-w-[120px]">
              <label className="block text-xs text-surface-500 mb-1">Symbol</label>
              <input
                type="text"
                value={symbol}
                onChange={(e) => setSymbol(e.target.value)}
                onKeyDown={handleKeyDown}
                placeholder="e.g. فولاد"
                className="w-full bg-surface-800 border border-surface-700 rounded-lg px-3 py-2 text-sm text-surface-100 outline-none focus:border-primary-500"
              />
            </div>

            {/* Instrument ID */}
            <div className="flex-1 min-w-[120px]">
              <label className="block text-xs text-surface-500 mb-1">Instrument ID</label>
              <input
                type="text"
                value={instrumentId}
                onChange={(e) => setInstrumentId(e.target.value)}
                onKeyDown={handleKeyDown}
                placeholder="instruments.id"
                className="w-full bg-surface-800 border border-surface-700 rounded-lg px-3 py-2 text-sm text-surface-100 font-mono outline-none focus:border-primary-500"
              />
            </div>

            {/* Date Start */}
            <div className="min-w-[120px]">
              <label className="block text-xs text-surface-500 mb-1">From date</label>
              <input
                type="text"
                value={dateStart}
                onChange={(e) => setDateStart(e.target.value)}
                onKeyDown={handleKeyDown}
                placeholder="1403-01-01"
                className="w-full bg-surface-800 border border-surface-700 rounded-lg px-3 py-2 text-sm text-surface-100 font-mono outline-none focus:border-primary-500"
              />
            </div>

            {/* Date End */}
            <div className="min-w-[120px]">
              <label className="block text-xs text-surface-500 mb-1">To date</label>
              <input
                type="text"
                value={dateEnd}
                onChange={(e) => setDateEnd(e.target.value)}
                onKeyDown={handleKeyDown}
                placeholder="1403-12-29"
                className="w-full bg-surface-800 border border-surface-700 rounded-lg px-3 py-2 text-sm text-surface-100 font-mono outline-none focus:border-primary-500"
              />
            </div>

            <label className="text-xs text-surface-500">Company name (API)
              <input value={company} onChange={(e) => setCompany(e.target.value)} maxLength={200}
                className="block bg-surface-800 border border-surface-700 rounded-lg px-3 py-2 text-surface-100" />
            </label>
            <label className="text-xs text-surface-500">Title (API)
              <input value={title} onChange={(e) => setTitle(e.target.value)} maxLength={500}
                className="block bg-surface-800 border border-surface-700 rounded-lg px-3 py-2 text-surface-100" />
            </label>
            <label className="text-xs text-surface-500">Date basis (API)
              <select value={dateField} onChange={(e) => setDateField(e.target.value)}
                className="block bg-surface-800 border border-surface-700 rounded-lg px-3 py-2 text-surface-100">
                <option value="date_send">Sent</option>
                <option value="date_publish">Published</option>
                <option value="date_title">In title</option>
              </select>
            </label>

            {/* Search button */}
            <button
              onClick={handleSearch}
              className="bg-surface-700 hover:bg-surface-600 text-surface-200 px-5 py-2 rounded-lg text-sm font-medium transition-colors"
            >
              Search DB
            </button>

            {/* Fetch button (lazy) */}
            <button
              onClick={handleLazyFetch}
              disabled={isFetching}
              className="bg-primary-600 hover:bg-primary-500 text-white px-5 py-2 rounded-lg text-sm font-medium transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
            >
              {isFetching ? "Fetching..." : `Fetch from API`}
            </button>

            {(isLoading || isFetching) && (
              <span className="w-2 h-2 rounded-full bg-accent-amber animate-pulse" />
            )}
          </div>

          {/* Fetch message */}
          {fetchMessage && (
            <div className="mt-3 text-xs text-accent-emerald">
              {fetchMessage}
            </div>
          )}

          {/* Result count */}
          {!isLoading && total > 0 && (
            <div className="mt-3 text-xs text-surface-500">
              {total.toLocaleString("en-US")} announcements found
              {symbol && ` for symbol "${symbol}"`}
              {instrumentId && ` | instrument_id: ${instrumentId}`}
            </div>
          )}
        </div>

        {providerResult && (
          <section className="space-y-3" aria-label="Codal API results">
            <div className="glass-card p-4 flex flex-wrap gap-3 text-sm">
              <span>API: page {providerResult.page} / {providerResult.count_page}; {providerResult.count_announcement} matching notices</span>
              {providerResult.account.usage_today_limit != null && (
                <span>Day: {providerResult.account.usage_today ?? "?"} / {providerResult.account.usage_today_limit}</span>
              )}
              {providerResult.account.usage_5min_limit != null && (
                <span>5 minutes: {providerResult.account.usage_5min ?? "?"} / {providerResult.account.usage_5min_limit}</span>
              )}
              <button type="button" disabled={providerResult.page <= 1 || isFetching}
                onClick={() => void doLazyFetch(Math.max(1, Math.min(providerResult.page - 1, providerResult.count_page)), activeProviderQuery)}>Previous API page</button>
              <button type="button" disabled={providerResult.page >= providerResult.count_page || isFetching}
                onClick={() => void doLazyFetch(providerResult.page + 1, activeProviderQuery)}>Next API page</button>
            </div>
            {providerResult.announcements.map((row) => <AnnouncementCard key={row.tracing_no} item={row} />)}
          </section>
        )}
        <h2 className="text-lg font-bold text-surface-100">Saved in database</h2>
        {/* ------ Results ------------------------------------------------------------------------------------------------------ */}
        {isLoading && announcements.length === 0 ? (
          <div className="space-y-3">
            {[1, 2, 3, 4, 5, 6].map((i) => (
              <AnnouncementSkeleton key={i} />
            ))}
          </div>
        ) : isError ? (
          <div className="text-center py-16 text-accent-rose">
            <p className="text-5xl mb-4">!</p>
            <p className="text-lg">Error loading announcements</p>
            <p className="text-sm mt-1 text-surface-500">Try again later</p>
          </div>
        ) : announcements.length > 0 ? (
          <>
            <div className="space-y-3">
              {announcements.map((item, i) => (
                <AnnouncementCard key={item.id ?? i} item={item} />
              ))}
            </div>

            {/* Pagination */}
            {totalPages > 1 && (
              <div className="flex items-center justify-center gap-2 py-3">
                <button
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                  disabled={page <= 1}
                  className="px-3 py-1.5 rounded-lg text-xs bg-surface-800 text-surface-400 hover:text-surface-200 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
                >
                  Prev
                </button>
                {Array.from({ length: Math.min(totalPages, 7) }, (_, i) => {
                  const pageNum = i + 1;
                  return (
                    <button
                      key={pageNum}
                      onClick={() => setPage(pageNum)}
                      className={`px-3 py-1.5 rounded-lg text-xs font-medium transition-colors ${
                        page === pageNum
                          ? "bg-primary-600 text-white"
                          : "bg-surface-800 text-surface-400 hover:text-surface-200"
                      }`}
                    >
                      {pageNum}
                    </button>
                  );
                })}
                {totalPages > 7 && <span className="text-surface-500 text-xs">...</span>}
                <button
                  onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                  disabled={page >= totalPages}
                  className="px-3 py-1.5 rounded-lg text-xs bg-surface-800 text-surface-400 hover:text-surface-200 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
                >
                  Next
                </button>
              </div>
            )}
          </>
        ) : (
          <div className="text-center py-16 text-surface-500">
            <p className="text-5xl mb-4">📭</p>
            <p className="text-lg">No announcements found</p>
            <p className="text-sm mt-1">Enter a symbol and click &ldquo;Fetch from API&rdquo; to get data</p>
          </div>
        )}

        {/* ------ How it works ------------------------------------------------------------------------------------ */}
        <div className="glass-card p-4 text-xs text-surface-500 space-y-1">
          <p className="font-medium text-surface-400">How it works</p>
          <p>
            Codal announcements require a symbol (<code>l18</code>) parameter. The batch sync
            cannot fetch them without a symbol. Use the <strong>Fetch from API</strong> button
            to pull announcements for a specific symbol on demand. Data is stored in the DB
            so subsequent queries are fast.
          </p>
          <p>
            <strong>Search DB</strong> queries the local database without calling the BrsApi.
            Use this to browse previously fetched data or filter by other fields.
          </p>
        </div>

        {/* ------ Quick Links ------------------------------------------------------------------------------------------ */}
        <div className="flex flex-wrap gap-2 text-xs">
          <Link href="/codal" className="text-surface-500 hover:text-surface-200 transition-colors px-2 py-1">
            Main Codal Page
          </Link>
          <Link href="/brsapi" className="text-surface-500 hover:text-surface-200 transition-colors px-2 py-1">
            BrsApi Dashboard
          </Link>
        </div>
      </div>
    </AppLayout>
  );
}
