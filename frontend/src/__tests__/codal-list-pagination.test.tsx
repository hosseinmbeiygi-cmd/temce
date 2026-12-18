import type { ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import CodalPage from "@/app/codal/page";

const api = vi.hoisted(() => ({ apiGet: vi.fn() }));
vi.mock("@/lib/api", () => api);
vi.mock("@/components/layout/AppLayout", () => ({
  default: ({ children }: { children: ReactNode }) => <>{children}</>,
}));
vi.mock("@/components/RahavardMarketingBanner", () => ({ default: () => null }));
vi.mock("@/components/DonutChart", () => ({ DonutChart: () => null }));
vi.mock("next/link", () => ({
  default: ({ children, href }: { children: ReactNode; href: string }) => <a href={href}>{children}</a>,
}));

const emptyMessage = "هیچ اطلاعیه‌ای یافت نشد";
const firstSymbol = "فولاد";
const otherSymbol = "شستا";

let client: QueryClient | undefined;

beforeEach(() => vi.resetAllMocks());
afterEach(() => {
  cleanup();
  client?.clear();
});

function renderPage() {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><CodalPage /></QueryClientProvider>);
}

function reports(symbol: string, start: number, length: number) {
  return Array.from({ length }, (_, i) => {
    const ordinal = start + i;
    // Exactly the local CodalReportResponse shape, not the legacy BrsApi card shape.
    return {
      id: `report-${symbol}-${ordinal}`,
      symbol,
      company_name: `Issuer ${symbol} ${ordinal}`,
      isin: "FIXTURE",
      report_type: "annual",
      fiscal_year: "1405",
      period: "12",
      audit_status: "audited",
      publish_date: "2026-12-06",
      attachment_url: "",
      summary: {},
      created_at: "",
    };
  });
}

function list(symbol: string, page: number, total: number) {
  const page_size = 50;
  const start = (page - 1) * page_size;
  return {
    success: true,
    // CodalListResponse has no total_pages field.
    data: { items: reports(symbol, start + 1, Math.max(0, Math.min(page_size, total - start))), total, page, page_size },
  };
}

describe("ordinary Codal list", () => {
  it("opens record 51 on page 2 with the same symbol and resets a new symbol to page 1", async () => {
    api.apiGet.mockImplementation(async (url: string) => {
      const request = new URL(url, "https://fixture.invalid");
      expect(request.pathname).toBe("/codal");
      const symbol = request.searchParams.get("symbol") ?? "all";
      return list(symbol, Number(request.searchParams.get("page")), symbol === firstSymbol ? 51 : 1);
    });
    renderPage();
    await screen.findByText("Issuer all 1");
    const scope = screen.getByText(/فقط اطلاعیه‌های موجود در پایگاه دادهٔ برنامه/);
    expect(scope).toBeVisible();
    expect(scope).toHaveTextContent("این فهرست کامل بودن پوشش کدال رسمی یا اطلاعیه‌های ذخیره‌شده روی دستگاه را نشان نمی‌دهد.");
    const symbol = screen.getByPlaceholderText("مثال: فولاد");

    fireEvent.change(symbol, { target: { value: firstSymbol } });
    await screen.findByText(`Issuer ${firstSymbol} 50`);
    fireEvent.click(await screen.findByRole("button", { name: "2" }));
    expect(await screen.findByText(`Issuer ${firstSymbol} 51`)).toBeInTheDocument();
    expect(screen.queryByText(`Issuer ${firstSymbol} 50`)).not.toBeInTheDocument();
    expect(api.apiGet).toHaveBeenCalledWith(`/codal?symbol=${encodeURIComponent(firstSymbol)}&page=2&page_size=50`);

    fireEvent.change(symbol, { target: { value: otherSymbol } });
    expect(await screen.findByText(`Issuer ${otherSymbol} 1`)).toBeInTheDocument();
    expect(api.apiGet).toHaveBeenCalledWith(`/codal?symbol=${encodeURIComponent(otherSymbol)}&page=1&page_size=50`);
    expect(api.apiGet).not.toHaveBeenCalledWith(`/codal?symbol=${encodeURIComponent(otherSymbol)}&page=2&page_size=50`);
  });

  it("does not report an unsuccessful HTTP-200 response as empty and retries the same query", async () => {
    api.apiGet.mockResolvedValueOnce({
      ...list("all", 1, 0),
      success: false,
      error: { message: "private fixture database detail" },
    }).mockResolvedValueOnce(list("all", 1, 1));
    renderPage();

    const failed = await screen.findByRole("alert");
    expect(failed).not.toHaveTextContent("private fixture database detail");
    expect(screen.queryByText(emptyMessage)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "تلاش دوباره" }));
    expect(await screen.findByText("Issuer all 1")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(api.apiGet.mock.calls).toEqual([
      ["/codal?page=1&page_size=50"],
      ["/codal?page=1&page_size=50"],
    ]);
  });

  it("shows transport failure as an error, not an empty archive", async () => {
    api.apiGet.mockRejectedValueOnce(new Error("fixture outage"));
    renderPage();
    await screen.findByRole("alert");
    expect(screen.queryByText(emptyMessage)).not.toBeInTheDocument();
  });

  it("shows the empty state on a successful empty database response", async () => {
    api.apiGet.mockResolvedValueOnce(list("all", 1, 0));
    renderPage();
    expect(await screen.findByText(emptyMessage)).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  });
});

