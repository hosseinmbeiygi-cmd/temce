import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import React from "react";

const apiMocks = vi.hoisted(() => ({
  apiGet: vi.fn(),
  apiPost: vi.fn(),
  apiPut: vi.fn(),
  apiDelete: vi.fn(),
}));

vi.mock("@/lib/api", () => ({
  apiGet: apiMocks.apiGet,
  apiPost: apiMocks.apiPost,
  apiPut: apiMocks.apiPut,
  apiDelete: apiMocks.apiDelete,
  extractItems: (response: { data?: { items?: unknown[] } }) => response?.data?.items ?? [],
}));
vi.mock("@/components/layout/AppLayout", () => ({ default: ({ children }: { children: React.ReactNode }) => <>{children}</> }));
vi.mock("@/components/Skeleton", () => ({ default: () => <div /> }));
vi.mock("@/components/SymbolSelector", () => ({ default: () => <div /> }));
vi.mock("@/components/alerts/MonitorWorkspace", () => ({ default: () => <div /> }));

import AlertsPage from "@/app/alerts/page";

const alert = {
  id: "alert-1",
  instrument_id: "",
  symbol: "فولاد",
  alert_type: "price_above",
  condition: { threshold: 100 },
  channels: ["console"],
  enabled: true,
  triggered_count: 0,
  last_triggered: null,
  description: "",
  created_at: "2026-12-06T00:00:00Z",
};

async function settle() {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
}

describe("AlertsPage history error state", () => {
  beforeEach(() => {
    apiMocks.apiGet.mockImplementation((endpoint: string) => {
      if (endpoint.startsWith("/alerts/?")) return Promise.resolve({ data: { items: [alert] } });
      return Promise.reject(new Error("history outage"));
    });
  });

  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it("does not present a failed history request as an empty history", async () => {
    render(<AlertsPage />);
    await settle();
    fireEvent.click(screen.getByRole("tab", { name: "هشدارهای آستانه‌ای" }));
    fireEvent.click(screen.getByRole("button", { name: "تاریخچه" }));
    await settle();

    expect(screen.getByRole("alert")).toHaveTextContent("دریافت تاریخچه هشدار ناموفق بود");
    expect(screen.queryByText("تاریخچه‌ای موجود نیست")).not.toBeInTheDocument();
  });

  it("shows a failure when deleting an alert does not succeed", async () => {
    apiMocks.apiDelete.mockRejectedValue(new Error("delete outage"));
    render(<AlertsPage />);
    await settle();
    fireEvent.click(screen.getByRole("tab", { name: "هشدارهای آستانه‌ای" }));
    fireEvent.click(screen.getByRole("button", { name: "حذف" }));
    fireEvent.click(screen.getByRole("button", { name: "تأیید حذف" }));
    await settle();

    expect(screen.getByRole("alert")).toHaveTextContent("delete outage");
  });

  it("does not delete an alert before the user confirms", async () => {
    render(<AlertsPage />);
    await settle();
    fireEvent.click(screen.getByRole("tab", { name: "هشدارهای آستانه‌ای" }));
    fireEvent.click(screen.getByRole("button", { name: "حذف" }));

    expect(apiMocks.apiDelete).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "لغو" })).toBeInTheDocument();
  });

  it("associates the threshold label with its numeric input", async () => {
    render(<AlertsPage />);
    await settle();
    fireEvent.click(screen.getByRole("tab", { name: "هشدارهای آستانه‌ای" }));
    fireEvent.click(screen.getByRole("button", { name: "هشدار جدید" }));

    expect(screen.getByLabelText("آستانهٔ قیمت")).toBeInTheDocument();
  });

  it("uses console delivery by default and sends Telegram only when selected", async () => {
    apiMocks.apiPost.mockResolvedValue({ data: {} });
    render(<AlertsPage />);
    await settle();
    fireEvent.click(screen.getByRole("tab", { name: "هشدارهای آستانه‌ای" }));
    fireEvent.click(screen.getByRole("button", { name: "هشدار جدید" }));
    fireEvent.click(screen.getByRole("button", { name: "⌨️ ورود دستی" }));
    fireEvent.change(screen.getByLabelText("نماد"), { target: { value: "فولاد" } });
    fireEvent.change(screen.getByLabelText("آستانهٔ قیمت"), { target: { value: "50000" } });
    expect(screen.getByLabelText("ثبت در برنامه")).toBeChecked();
    fireEvent.click(screen.getByLabelText("تلگرام"));
    fireEvent.submit(screen.getByRole("button", { name: "ایجاد هشدار" }).closest("form")!);
    await settle();

    expect(apiMocks.apiPost).toHaveBeenCalledWith("/alerts/", expect.objectContaining({
      channels: ["console", "telegram"],
    }));
  });

  it("connects each page tab to its selected panel", async () => {
    render(<AlertsPage />);
    await settle();

    const monitorTab = screen.getByRole("tab", { name: "پایش ابزارها" });
    expect(monitorTab).toHaveAttribute("aria-controls", "alerts-panel-monitors");
    expect(screen.getByRole("tabpanel", { name: "پایش ابزارها" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("tab", { name: "هشدارهای آستانه‌ای" }));
    expect(screen.getByRole("tabpanel", { name: "هشدارهای آستانه‌ای" })).toBeInTheDocument();
  });
});
