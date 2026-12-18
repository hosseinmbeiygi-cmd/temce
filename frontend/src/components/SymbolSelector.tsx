"use client";

import { useState, useMemo, useRef, useEffect, useCallback } from "react";
import { createPortal } from "react-dom";
import { useQuery } from "@tanstack/react-query";
import { apiGet } from "@/lib/api";
import { useSectorCounts } from "@/hooks/useSectorCounts";
import { sectorBadge } from "@/lib/sectors";

interface SuggestionItem {
  symbol: string;
  name: string;
  sector?: string;
}

// ── Market filter tabs ──
// Real symbol counts per market come from `GET /symbols/sectors`; this static
// list is only a fallback when the backend is unreachable.

const FALLBACK_MARKETS: { key: string; label: string }[] = [
  { key: "", label: "همه" },
  { key: "سهام", label: "سهام" },
  { key: "صندوق", label: "صندوق" },
  { key: "طلا و سکه", label: "طلا و سکه" },
  { key: "ارز", label: "ارز" },
  { key: "رمزارز", label: "رمزارز" },
  { key: "کامودیتی", label: "کامودیتی" },
  { key: "بورس کالا", label: "بورس کالا" },
];

/**
 * Shared SymbolSelector — searchable dropdown for stock symbols.
 * Uses `/symbols/search` (static catalog) then falls back to `/instruments/search`.
 */
export default function SymbolSelector({
  value,
  onChange,
  placeholder = "انتخاب نماد...",
  marketFilter,
  onMarketFilterChange,
}: {
  value: string;
  onChange: (s: string) => void;
  placeholder?: string;
  marketFilter?: string;
  onMarketFilterChange?: (m: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  // The dropdown renders through a portal at body level with fixed coords:
  // glass-cards use backdrop-filter (a stacking context with z-auto), so an
  // absolute z-50 dropdown inside the card got painted UNDER later sibling
  // cards (e.g. a monitor row) — suggestions became unclickable as soon as any
  // monitor existed. A portal escapes every stacking context and overflow.
  const [menuPos, setMenuPos] = useState<{ top: number; left: number } | null>(null);

  const reposition = useCallback(() => {
    const r = triggerRef.current?.getBoundingClientRect();
    if (!r) return;
    const width = 340;
    const left = Math.max(8, Math.min(r.right - width, window.innerWidth - width - 8));
    const top = r.bottom + 4;
    // The market ticker scrolls continuously → scroll events fire every frame.
    // Setting a fresh object here would re-render (and replace) the portal DOM
    // several times a second, so clicks never landed on a stable node. Only
    // commit when the coordinates actually moved.
    setMenuPos((prev) =>
      prev && prev.top === top && prev.left === left ? prev : { top, left },
    );
  }, []);

  const openMenu = useCallback(() => {
    reposition();
    setOpen(true);
  }, [reposition]);

  // keep the fixed menu anchored while any container scrolls or the window resizes
  useEffect(() => {
    if (!open) return;
    window.addEventListener("scroll", reposition, true);
    window.addEventListener("resize", reposition);
    return () => {
      window.removeEventListener("scroll", reposition, true);
      window.removeEventListener("resize", reposition);
    };
  }, [open, reposition]);

  // close on outside pointerdown — the portal lives on <body>, outside this
  // component's DOM subtree, so the check is explicit
  useEffect(() => {
    if (!open) return;
    const onPointerDown = (e: PointerEvent) => {
      const t = e.target as Node;
      if (menuRef.current?.contains(t) || triggerRef.current?.contains(t)) return;
      setOpen(false);
      setQuery("");
    };
    document.addEventListener("pointerdown", onPointerDown);
    return () => document.removeEventListener("pointerdown", onPointerDown);
  }, [open]);

  const { data: suggestions = [], isLoading } = useQuery({
    queryKey: ["symbol-search", query],
    queryFn: async (): Promise<SuggestionItem[]> => {
      if (!query.trim()) return [];
      // Try static catalog first (DB-free, has sector info)
      try {
        const res = await apiGet<{ success: boolean; data: SuggestionItem[] }>(
          `/symbols/search?q=${encodeURIComponent(query)}&limit=20`
        );
        if (res?.data?.length) return res.data;
      } catch { /* fall through */ }
      // Fallback to instruments search
      try {
        const res = await apiGet<{ success: boolean; data: { items: SuggestionItem[] } }>(
          `/instruments/search?q=${encodeURIComponent(query)}&page_size=8`
        );
        return res?.data?.items || [];
      } catch {
        return [];
      }
    },
    enabled: open && query.length > 0,
  });

  // ── Real market-sector counts from the server ──
  const { counts: sectorCounts, total: totalCount } = useSectorCounts();

  const markets = useMemo(() => {
    const keys = Object.keys(sectorCounts);
    if (!keys.length) return FALLBACK_MARKETS;
    return [
      { key: "", label: "همه" },
      ...keys.map((k) => ({ key: k, label: k })),
    ];
  }, [sectorCounts]);


  // ── Market filter tabs ──

  const filtered = marketFilter
    ? suggestions.filter((s) => s.sector === marketFilter)
    : suggestions;

  // Surface the best match first: an exact ticker (فولاد) must not sit below a
  // screenful of derivative instruments (IME_* گواهی/آتی/اختیار of the same
  // name) — inside the max-height list it scrolled out of view and the plain
  // stock became unclickable.
  const q = query.trim();
  const ranked = q
    ? [...filtered].sort((a, b) => {
        const rank = (s: SuggestionItem) =>
          s.symbol === q ? 0 : s.symbol.startsWith(q) ? 1 : 2;
        return rank(a) - rank(b);
      })
    : filtered;

  return (
    <div className="relative">
      <button
        ref={triggerRef}
        onClick={() => (open ? setOpen(false) : openMenu())}
        className="flex items-center gap-2 bg-surface-800 hover:bg-surface-700 border border-surface-700 rounded-xl px-4 py-2.5 text-white font-mono font-bold text-base transition-colors min-w-[120px]"
      >
        {value || placeholder}
        <span className="text-xs text-surface-500">{open ? "▲" : "▼"}</span>
      </button>
      {open && menuPos && typeof document !== "undefined" &&
        createPortal(
          <div
            ref={menuRef}
            className="fixed z-[100] bg-surface-800 border border-surface-700 rounded-xl shadow-2xl overflow-hidden"
            style={{ top: menuPos.top, left: menuPos.left, width: 340 }}
          >
            {/* Search input */}
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="جستجوی نماد..."
              className="w-full bg-surface-900 px-4 py-2.5 text-sm text-white border-b border-surface-700 outline-none placeholder-surface-500"
              autoFocus
            />

            {/* Market filter tabs — counts from GET /symbols/sectors */}
            {markets.length > 0 && (
              <div className="flex gap-1 px-3 py-2 border-b border-surface-700/50 overflow-x-auto flex-wrap">
                {markets.map((m) => {
                  const active = (marketFilter || "") === m.key;
                  const count = m.key ? sectorCounts[m.key] ?? 0 : totalCount;
                  return (
                    <button
                      key={m.key}
                      onClick={() => onMarketFilterChange?.(m.key)}
                      title={`${m.label}: ${count.toLocaleString("en-US")} نماد`}
                      className={`text-[10px] px-2 py-0.5 rounded-full whitespace-nowrap transition-colors ${
                        active
                          ? "bg-primary-600 text-white shadow-sm"
                          : "bg-surface-900 text-surface-400 hover:text-surface-200"
                      }`}
                    >
                      {m.label}
                      {count > 0 && (
                        <span className="mr-1 opacity-60">{count.toLocaleString("en-US")}</span>
                      )}
                    </button>
                  );
                })}
              </div>
            )}

            {/* Results */}
            <div className="max-h-64 overflow-y-auto">
              {isLoading && (
                <div className="px-4 py-3 text-xs text-surface-500">در حال جستجو...</div>
              )}
              {!isLoading &&
                ranked.map((s) => (
                  <button
                    key={s.symbol}
                    onClick={() => {
                      onChange(s.symbol);
                      setOpen(false);
                      setQuery("");
                    }}
                    className={`w-full text-right px-4 py-2.5 text-sm hover:bg-surface-700 transition-colors ${
                      s.symbol === value
                        ? "bg-primary-600/20 text-primary-300"
                        : "text-surface-200"
                    }`}
                  >
                    <div className="flex items-center justify-between">
                      <div className="flex items-center gap-2 min-w-0">
                        <span className="font-mono font-bold shrink-0">{s.symbol}</span>
                        {s.name && (
                          <span className="text-xs text-surface-500 truncate max-w-[120px]">
                            {s.name}
                          </span>
                        )}
                      </div>
                      {s.sector && (
                        <span
                          className={`text-[9px] px-1.5 py-0.5 rounded shrink-0 ${sectorBadge(s.sector)}`}
                        >
                          {s.sector}
                        </span>
                      )}
                    </div>
                  </button>
                ))}
              {!isLoading && ranked.length === 0 && query && (
                <div className="px-4 py-3 text-xs text-surface-500">نتیجه‌ای یافت نشد</div>
              )}
            </div>
          </div>,
          document.body,
        )}
    </div>
  );
}
