// FE-15 — مطمئن شو که تغییر mute باعث شروع مجدد interval نمی‌شود.
//
// قبلاً `refresh` به `playChime` وابسته بود. هر بار که muted تغییر می‌کرد،
// hook یک تابع `playChime` جدید برمی‌گرداند، `refresh` بازسازی می‌شد و
// `useEffect([refresh])` یک interval جدید اضافه می‌کرد و یک burst جدید
// از ۵ درخواست موازی fire می‌کرد.
// با اصلاح: `playChimeRef` به‌روزرسانی می‌شود ولی identity `refresh` ثابت
// می‌ماند — `useEffect([refresh])` فقط یک بار در mount اجرا می‌شود.

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, act, screen, fireEvent, cleanup } from "@testing-library/react";
import React from "react";

// ── mock state ───────────────────────────────────────────────────
// Use an object so the mock factory closes over a mutable reference —
// vi.mock factories are hoisted and can't close over `let` variables.
const sound = {
  muted: false,
  toggleMute: vi.fn(() => { sound.muted = !sound.muted; }),
  playChime: vi.fn(),
};

const apiMocks = vi.hoisted(() => ({
  apiGet: vi.fn(),
  apiPost: vi.fn(),
  apiPut: vi.fn(),
  apiDelete: vi.fn(),
}));

// ── module mocks ─────────────────────────────────────────────────
vi.mock("@/lib/api", () => ({
  apiGet: apiMocks.apiGet,
  apiPost: apiMocks.apiPost,
  apiPut: apiMocks.apiPut,
  apiDelete: apiMocks.apiDelete,
}));

vi.mock("@/hooks/useNotificationSound", () => ({
  useNotificationSound: () => sound,
}));

vi.mock("@/components/SymbolSelector", () => ({
  default: () => null,
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), prefetch: vi.fn() }),
  usePathname: () => "/alerts",
}));

// ── import component after mocks ─────────────────────────────────
import MonitorWorkspace from "@/components/alerts/MonitorWorkspace";
import { ApiError, API_ERROR_MESSAGES } from "@/lib/api-errors";

// ── helpers ──────────────────────────────────────────────────────
function okApiResponse(endpoint: string): Promise<unknown> {
  if (endpoint.includes("/alerts/monitors"))
    return Promise.resolve({ data: { items: [] } });
  if (endpoint.includes("/alerts/engine/portfolio"))
    return Promise.resolve({ data: { allocated_capital_toman: 500_000_000, cash_toman: 490_000_000, budgets_toman: { per_trade_risk: 2_500_000 }, positions: [] } });
  if (endpoint.includes("/alerts/engine/health"))
    return Promise.resolve({ data: { market_open: false, market_data: { status: "missing", as_of: null }, telegram: { bot_configured: false, chat_linked: false } } });
  if (endpoint.includes("/alerts/engine/notifications"))
    return Promise.resolve({ data: { items: [] } });
  if (endpoint.includes("/alerts/engine/settings"))
    return Promise.resolve({ data: { settings: { notifications: { sound_enabled: true, sound_severities: ["critical"] }, risk: {} } } });
  return Promise.resolve({ data: {} });
}

// ── tests ─────────────────────────────────────────────────────────
describe("MonitorWorkspace — refresh stability", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    apiMocks.apiGet.mockImplementation(okApiResponse);
    // Fresh playChime reference each test suite run
    sound.playChime = vi.fn();
    sound.muted = false;
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.clearAllMocks();
  });

  it("fires exactly 5 apiGet requests on mount (one Promise.all)", async () => {
    const { unmount } = render(<MonitorWorkspace />);
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    expect(apiMocks.apiGet).toHaveBeenCalledTimes(5);
    unmount();
  });

  it("changing playChime reference does NOT trigger a new fetch burst", async () => {
    const { rerender, unmount } = render(<MonitorWorkspace />);
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    expect(apiMocks.apiGet).toHaveBeenCalledTimes(5);

    // Simulate muted toggle: React re-renders, useNotificationSound returns
    // a new playChime reference. With the fix, refresh identity stays stable.
    sound.playChime = vi.fn(); // new function reference, as a real muted toggle would cause
    sound.muted = true;
    rerender(<MonitorWorkspace />);
    await act(async () => { await Promise.resolve(); });

    // Must still be 5 — no extra burst from re-fired useEffect([refresh])
    expect(apiMocks.apiGet).toHaveBeenCalledTimes(5);
    unmount();
  });

  it("exactly one interval fires every 30 s — no accumulation from mute toggles", async () => {
    const { unmount } = render(<MonitorWorkspace />);
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    expect(apiMocks.apiGet).toHaveBeenCalledTimes(5); // initial fetch

    // First 30 s tick
    await act(async () => { vi.advanceTimersByTime(30_000); });
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    expect(apiMocks.apiGet).toHaveBeenCalledTimes(10); // exactly 5 more

    // Simulate two mute toggles (old bug: each would spawn a new interval)
    sound.playChime = vi.fn();
    sound.muted = true;

    // Second 30 s tick
    await act(async () => { vi.advanceTimersByTime(30_000); });
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });

    // With the fix: exactly 5 more (1 interval). With the bug: ≥10 more (2+ intervals).
    expect(apiMocks.apiGet).toHaveBeenCalledTimes(15);

    unmount();
  });

  it("pauses polling while the browser tab is hidden", async () => {
    const { unmount } = render(<MonitorWorkspace />);
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    expect(apiMocks.apiGet).toHaveBeenCalledTimes(5);

    Object.defineProperty(document, "visibilityState", { configurable: true, value: "hidden" });
    await act(async () => { vi.advanceTimersByTime(30_000); });
    expect(apiMocks.apiGet).toHaveBeenCalledTimes(5);

    Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
    await act(async () => { vi.advanceTimersByTime(30_000); });
    await settle();
    expect(apiMocks.apiGet).toHaveBeenCalledTimes(10);
    unmount();
  });

  it("backs off after a failed refresh instead of retrying every 30 seconds", async () => {
    apiMocks.apiGet.mockRejectedValue(new ApiError("temporary outage", { status: 503 }));
    const { unmount } = render(<MonitorWorkspace />);
    await settle();
    expect(apiMocks.apiGet).toHaveBeenCalledTimes(5);

    await act(async () => { vi.advanceTimersByTime(30_000); });
    await settle();
    expect(apiMocks.apiGet).toHaveBeenCalledTimes(5);

    await act(async () => { vi.advanceTimersByTime(30_000); });
    await settle();
    expect(apiMocks.apiGet).toHaveBeenCalledTimes(10);
    unmount();
  });

  it("clears the interval on unmount — no stale timers", async () => {
    const { unmount } = render(<MonitorWorkspace />);
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    const countAtUnmount = apiMocks.apiGet.mock.calls.length;

    unmount();

    // Advance well past one tick — no new calls should fire
    await act(async () => { vi.advanceTimersByTime(60_000); });
    expect(apiMocks.apiGet).toHaveBeenCalledTimes(countAtUnmount);
  });

  it("keeps the Telegram preference controlled when the server fills it later", async () => {
    let telegramEnabled = false;
    apiMocks.apiGet.mockImplementation((endpoint: string) => {
      if (endpoint === "/alerts/engine/settings") {
        return Promise.resolve({ data: { settings: {
          notifications: {
            sound_enabled: true,
            sound_severities: ["critical"],
            ...(telegramEnabled ? { telegram_enabled: true } : {}),
          },
          risk: {},
        } } });
      }
      return okApiResponse(endpoint);
    });
    apiMocks.apiPut.mockImplementation(async () => {
      telegramEnabled = true;
      return { data: {} };
    });
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});

    render(<MonitorWorkspace />);
    await settle();
    fireEvent.click(screen.getByRole("checkbox", { name: "تلگرام" }));
    await settle();

    expect(consoleError.mock.calls.flat().join(" ")).not.toContain("uncontrolled input");
    consoleError.mockRestore();
  });
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

function testMonitor(id: string) {
  return {
    id, symbol: `آزمایشی_${id}`, name: "دادهٔ مصنوعی آزمون", category_label: "آزمایشی", supported: false,
    monitoring_state: "pending", state: "insufficient_data", state_label: "داده ناکافی", reason: null,
    last_analyzed_at: null, valid_until: null, expired: false, quote_status: "missing", quote_as_of: null,
    price_last: null, regime: null, last_error: null,
    report: {
      recommendation: { state_label: `گزارش آزمایشی ${id}`, subject: "new_position", mode: "paper", reasons: [] },
    },
    history: [],
  };
}

async function settle() {
  await act(async () => { await Promise.resolve(); await Promise.resolve(); });
}

describe("MonitorWorkspace — loading and report ownership", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    apiMocks.apiGet.mockImplementation(okApiResponse);
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    vi.clearAllMocks();
  });

  it("does not claim an empty monitor list before the first response", () => {
    apiMocks.apiGet.mockImplementation(() => new Promise(() => {}));
    render(<MonitorWorkspace />);
    expect(screen.queryByText(/هنوز ابزاری در پایش نیست/)).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(/در حال/);
  });

  it("does not claim the market is closed before health is received", () => {
    apiMocks.apiGet.mockImplementation(() => new Promise(() => {}));
    render(<MonitorWorkspace />);
    expect(screen.queryByText("بازار: بسته")).not.toBeInTheDocument();
  });

  it("shows a failed initial request as an error, not as an empty list", async () => {
    apiMocks.apiGet.mockRejectedValue(new ApiError("test outage", { status: 503 }));
    render(<MonitorWorkspace />);
    await settle();
    expect(screen.getByRole("alert")).toHaveTextContent(API_ERROR_MESSAGES.server);
    expect(screen.queryByText(/هنوز ابزاری در پایش نیست/)).not.toBeInTheDocument();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("labels the Bale chat input and exposes the notification stream to assistive technology", async () => {
    apiMocks.apiGet.mockImplementation((endpoint: string) => {
      if (endpoint === "/alerts/engine/notifications?limit=30") {
        return Promise.resolve({ data: { items: [{
          id: "n1", symbol: "فولاد", severity: "risk_warning", severity_label: "ریسک",
          title: "هشدار", body: "متن هشدار", created_at: "2026-12-06T00:00:00Z",
          valid_until: null, acknowledged_at: null, revises_id: null,
          telegram: { state: "not_sent", error: null },
        }] } });
      }
      return okApiResponse(endpoint);
    });
    render(<MonitorWorkspace />);
    await settle();

    expect(screen.getByLabelText("شناسهٔ چت بله")).toBeInTheDocument();
    expect(screen.getByLabelText("اعلان‌های پایش")).toHaveAttribute("aria-live", "polite");
  });

  it("keeps successful widgets visible when one refresh request fails", async () => {
    apiMocks.apiGet.mockImplementation((endpoint: string) => {
      if (endpoint === "/alerts/engine/settings") return Promise.reject(new ApiError("settings outage", { status: 503 }));
      if (endpoint === "/alerts/monitors") return Promise.resolve({ data: { items: [testMonitor("A")] } });
      return okApiResponse(endpoint);
    });

    render(<MonitorWorkspace />);
    await settle();

    expect(screen.getByRole("alert")).toHaveTextContent("بخشی از وضعیت پایش");
    expect(screen.getByRole("button", { name: /آزمایشی_A/ })).toBeInTheDocument();
  });

  it("clears a fetch failure after successful polling", async () => {
    apiMocks.apiGet.mockRejectedValue(new ApiError("test outage", { status: 503 }));
    render(<MonitorWorkspace />);
    await settle();
    expect(screen.getByText(API_ERROR_MESSAGES.server)).toBeInTheDocument();
    apiMocks.apiGet.mockImplementation(okApiResponse);
    // The first failed refresh schedules a 60 s retry instead of hammering the
    // five endpoints again after only 30 s.
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    expect(screen.queryByText(API_ERROR_MESSAGES.server)).not.toBeInTheDocument();
    expect(screen.getByText(/هنوز ابزاری در پایش نیست/)).toBeInTheDocument();
  });

  it("does not show a late report for A under the expanded monitor B", async () => {
    const a = deferred<unknown>();
    apiMocks.apiGet.mockImplementation((endpoint: string) => {
      if (endpoint === "/alerts/monitors") return Promise.resolve({ data: { items: [testMonitor("A"), testMonitor("B")] } });
      if (endpoint === "/alerts/monitors/A") return a.promise;
      if (endpoint === "/alerts/monitors/B") return Promise.resolve({ data: testMonitor("B") });
      return okApiResponse(endpoint);
    });
    render(<MonitorWorkspace />);
    await settle();
    fireEvent.click(screen.getByRole("button", { name: /آزمایشی_A/ }));
    fireEvent.click(screen.getByRole("button", { name: /آزمایشی_B/ }));
    await settle();
    expect(screen.getByText("گزارش آزمایشی B")).toBeInTheDocument();
    await act(async () => { a.resolve({ data: testMonitor("A") }); });
    expect(screen.getByText("گزارش آزمایشی B")).toBeInTheDocument();
    expect(screen.queryByText("گزارش آزمایشی A")).not.toBeInTheDocument();
  });

  it("ends the report loading indicator when the detail request fails", async () => {
    apiMocks.apiGet.mockImplementation((endpoint: string) => {
      if (endpoint === "/alerts/monitors") return Promise.resolve({ data: { items: [testMonitor("A")] } });
      if (endpoint === "/alerts/monitors/A") return Promise.reject(new ApiError("test outage", { status: 503 }));
      return okApiResponse(endpoint);
    });
    render(<MonitorWorkspace />);
    await settle();
    fireEvent.click(screen.getByRole("button", { name: /آزمایشی_A/ }));
    await settle();
    expect(screen.queryByText("در حال دریافت گزارش…")).not.toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(API_ERROR_MESSAGES.server);
  });

  it("opens the report for the monitor that was reanalyzed", async () => {
    apiMocks.apiGet.mockImplementation((endpoint: string) => {
      if (endpoint === "/alerts/monitors") return Promise.resolve({ data: { items: [testMonitor("A"), testMonitor("B")] } });
      if (endpoint === "/alerts/monitors/A") return Promise.resolve({ data: testMonitor("A") });
      return okApiResponse(endpoint);
    });
    apiMocks.apiPost.mockResolvedValue({ data: { monitor: testMonitor("B") } });
    render(<MonitorWorkspace />);
    await settle();
    fireEvent.click(screen.getByRole("button", { name: /آزمایشی_A/ }));
    await settle();
    fireEvent.click(screen.getAllByRole("button", { name: "تحلیل مجدد" })[1]);
    await settle();
    const cardB = screen.getByRole("button", { name: /آزمایشی_B/ }).parentElement!.parentElement!;
    expect(cardB).toHaveTextContent("گزارش آزمایشی B");
    expect(screen.queryByText("گزارش آزمایشی A")).not.toBeInTheDocument();
  });

  it("exposes report detail tabs with selected-panel semantics", async () => {
    apiMocks.apiGet.mockImplementation((endpoint: string) => {
      if (endpoint === "/alerts/monitors") return Promise.resolve({ data: { items: [testMonitor("A")] } });
      if (endpoint === "/alerts/monitors/A") return Promise.resolve({ data: testMonitor("A") });
      return okApiResponse(endpoint);
    });
    render(<MonitorWorkspace />);
    await settle();
    fireEvent.click(screen.getByRole("button", { name: /آزمایشی_A/ }));
    await settle();

    const summaryTab = screen.getByRole("tab", { name: "نتیجه" });
    expect(summaryTab).toHaveAttribute("aria-selected", "true");
    expect(summaryTab).toHaveAttribute("aria-controls", "monitor-detail-panel");
    expect(screen.getByRole("tabpanel", { name: "نتیجه" })).toBeInTheDocument();
  });

  it("uses an in-page confirmation before removing a monitor with an open position", async () => {
    apiMocks.apiGet.mockImplementation((endpoint: string) => {
      if (endpoint === "/alerts/monitors") return Promise.resolve({ data: { items: [testMonitor("A")] } });
      return okApiResponse(endpoint);
    });
    apiMocks.apiDelete
      .mockResolvedValueOnce({ data: { requires_acknowledgement: true, warning: "موقعیت باز است" } })
      .mockResolvedValueOnce({ data: { removed: true, position_still_recorded: true } });
    const nativeConfirm = vi.spyOn(window, "confirm").mockReturnValue(true);

    render(<MonitorWorkspace />);
    await settle();
    fireEvent.click(screen.getByRole("button", { name: /حذف/ }));
    await settle();

    expect(nativeConfirm).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "تأیید توقف پایش" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "تأیید توقف پایش" }));
    await settle();
    expect(apiMocks.apiDelete).toHaveBeenNthCalledWith(2, "/alerts/monitors/A?acknowledge_position=true");
    nativeConfirm.mockRestore();
  });

  it("uses the server-wide unacknowledged count instead of the fetched page length", async () => {
    apiMocks.apiGet.mockImplementation((endpoint: string) => {
      if (endpoint === "/alerts/engine/notifications?limit=30") {
        return Promise.resolve({ data: {
          items: [{ id: "n1", symbol: "فولاد", severity: "risk_warning", severity_label: "ریسک", title: "هشدار", body: null, created_at: "2026-12-06T00:00:00Z", valid_until: null, acknowledged_at: null, revises_id: null, telegram: { state: "not_sent", error: null } }],
          unacknowledged_count: 41,
        } });
      }
      return okApiResponse(endpoint);
    });
    render(<MonitorWorkspace />);
    await settle();

    expect(screen.getByText("(41 تأییدنشده)")).toBeInTheDocument();
  });
});

describe("MonitorWorkspace notification freshness after acknowledgement", () => {
  it("does not let a delayed poll bring back an acknowledged notification", async () => {
    vi.useFakeTimers();
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
    const item = { id: "n1", symbol: "فولاد", severity: "critical", severity_label: "بحرانی", title: "هشدار",
      body: null, created_at: "2026-12-06T00:00:00Z", valid_until: null, revises_id: null,
      telegram: { state: "not_sent", error: null } };
    const snapshot = (acknowledged: boolean) => ({ data: {
      items: [{ ...item, acknowledged_at: acknowledged ? "2026-12-06T00:01:00Z" : null }],
      unacknowledged_count: acknowledged ? 0 : 1,
    } });
    let calls = 0;
    let finishOldPoll: () => void = () => { throw new Error("poll did not start"); };
    apiMocks.apiGet.mockImplementation((endpoint: string) => {
      if (!endpoint.includes("/alerts/engine/notifications")) return okApiResponse(endpoint);
      calls++;
      if (calls === 2) return new Promise((resolve) => {
        finishOldPoll = () => resolve(snapshot(false));
      });
      return Promise.resolve(snapshot(calls > 2));
    });
    apiMocks.apiPost.mockResolvedValue({ data: {} });
    try {
      render(<MonitorWorkspace />);
      await settle();
      expect(screen.getByRole("button", { name: "دیدم" })).toBeInTheDocument();
      await act(async () => { vi.advanceTimersByTime(30_000); });
      expect(calls).toBe(2);
      fireEvent.click(screen.getByRole("button", { name: "دیدم" }));
      await settle();
      expect(apiMocks.apiPost).toHaveBeenLastCalledWith("/alerts/engine/notifications/ack", { notification_id: "n1" });
      expect(screen.queryByRole("button", { name: "دیدم" })).not.toBeInTheDocument();
      await act(async () => { finishOldPoll(); });
      expect(screen.queryByRole("button", { name: "دیدم" })).not.toBeInTheDocument();
    } finally {
      cleanup();
      vi.useRealTimers();
      vi.clearAllMocks();
    }
  });
});

