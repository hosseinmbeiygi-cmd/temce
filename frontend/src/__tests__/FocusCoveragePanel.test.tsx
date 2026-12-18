import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import FocusCoveragePanel from "@/components/alerts/FocusCoveragePanel";

const { get } = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock("@/lib/api", () => ({ apiGet: get }));

function open() {
  render(<FocusCoveragePanel />);
  expect(get).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "نمایش وضعیت به‌روزرسانی" }));
}
const pending = () => act(async () => Promise.resolve());

describe("alert focus coverage", () => {
  beforeEach(() => { get.mockReset(); });
  afterEach(() => { cleanup(); vi.useRealTimers(); });

  it("preserves 17-digit IDs, provenance, and unknown datasets", async () => {
    get.mockResolvedValue({ data: { items: [{
      instrument_id: "37281199178613855",
      symbol: "سیدکو",
      datasets: {
        quote: { state: "fresh", as_of: "2026-12-07T06:30:00Z", source: "tsetmc" },
        daily: { state: "stale", as_of: "2026-12-06", source: "brsapi" },
        intraday: { state: "fresh", as_of: "2026-12-07T06:30:00", source: null },
      },
    }] } });
    open();
    const card = await screen.findByRole("article");
    expect(get).toHaveBeenCalledWith("/alerts/focus-status");
    expect(within(card).getByText("37281199178613855")).toBeInTheDocument();
    expect(within(card).getByText("TSETMC (اصلی)")).toBeInTheDocument();
    expect(within(card).getByText("BrsApi (پشتیبان)")).toBeInTheDocument();
    expect(within(card).getAllByText("به‌روز")).toHaveLength(1);
    expect(within(card).getAllByText("تأیید نشده")).toHaveLength(4);
  });

  it("does not treat a rounded numeric identifier as verified", async () => {
    get.mockResolvedValue({ data: { items: [{
      instrument_id: 37281199178613860, symbol: "سیدکو",
      datasets: { quote: { state: "fresh", as_of: "2026-12-07T06:30:00Z", source: "tsetmc" } },
    }] } });
    open();
    expect(await screen.findByText("شناسهٔ رسمی تأیید نشده")).toBeInTheDocument();
    expect(screen.queryByText("به‌روز")).not.toBeInTheDocument();
    expect(screen.queryByText("TSETMC (اصلی)")).not.toBeInTheDocument();
  });

  it("clears old freshness after a failed refresh and retries on demand", async () => {
    vi.useFakeTimers();
    get.mockResolvedValueOnce({ data: { items: [{
      instrument_id: "37281199178613855", symbol: "سیدکو",
      datasets: { quote: { state: "fresh", as_of: "2026-12-07", source: "tsetmc" } },
    }] } }).mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce({ data: { items: [] } });
    open();
    await pending();
    expect(screen.getByText("به‌روز")).toBeInTheDocument();
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    expect(screen.getByText("وضعیت به‌روزرسانی تأیید نشد.")).toBeInTheDocument();
    expect(screen.queryByText("به‌روز")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "تلاش دوباره" }));
    await pending();
    expect(screen.getByText("نماد فعالی برای پایش اولویت‌دار گزارش نشده است.")).toBeInTheDocument();
  });
});

