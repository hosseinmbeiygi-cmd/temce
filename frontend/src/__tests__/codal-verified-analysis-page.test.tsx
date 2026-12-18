import React from "react";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import CodalAnalysisPage from "@/app/codal/analysis/[symbol]/page";

const api = vi.hoisted(() => ({ apiGet: vi.fn() }));
vi.mock("@/lib/api", () => api);
vi.mock("next/navigation", () => ({ useParams: () => ({ symbol: "مدیر" }) }));
vi.mock("@/components/layout/AppLayout", () => ({ default: ({ children }: { children: React.ReactNode }) => children }));

beforeEach(() => vi.clearAllMocks());
afterEach(() => cleanup());

const filing = {
  filing_key: "trace:12345", tracing_no: 12345, published_on: "2026-12-06",
  title: "اصلاحیه صورت مالی", category_fa: "صورت مالی", report_url: "/Reports/Decision.aspx?LetterSerial=AA%3D%3D",
  audit_status: "audited", amended: true,
};

function openPage(payload: unknown) {
  api.apiGet.mockImplementation(async (url: string) => url.includes("/verified-analysis")
    ? { success: true, data: payload }
    : { success: false });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><CodalAnalysisPage /></QueryClientProvider>);
  return screen.findByRole("region", { name: "بررسی مستند اطلاعیه‌های کدال" });
}

describe("verified disclosures in the dedicated Codal page", () => {
  it("renders official evidence when the legacy analysis is absent", async () => {
    const panel = await openPage({
      status: "partial", source: "stored_codal_links", refresh_state: "network_not_requested",
      filings: [filing], category_counts: { financial_statement: 1 }, amendment_count: 1, matched_count: 1,
    });
    const link = await within(panel).findByRole("link", { name: filing.title });
    expect(link).toHaveAttribute("href", "https://codal.ir/Reports/Decision.aspx?LetterSerial=AA%3D%3D");
    expect(within(panel).getByText("12345")).toBeInTheDocument();
    expect(within(panel).getByText("طبق عنوان: حسابرسی‌شده")).toBeInTheDocument();
    expect(within(panel).getByText("کدال به‌صورت زنده استعلام نشد.")).toBeInTheDocument();
    expect(panel).toHaveTextContent("پوشش کامل بازار یا همهٔ دوره‌ها تأیید نشده است.");
  });

  it("does not render a link to an unverified URL and propagates the filters", async () => {
    const panel = await openPage({ status: "partial", filings: [{ ...filing, report_url: "https://codal.ir.example/Reports/a" }] });
    await within(panel).findByText(filing.title);
    expect(within(panel).queryByRole("link", { name: filing.title })).not.toBeInTheDocument();
    fireEvent.change(within(panel).getByLabelText("تا تاریخ میلادی"), { target: { value: "2026-12-02" } });
    fireEvent.change(within(panel).getByLabelText("تعداد نمایش"), { target: { value: "20" } });
    await waitFor(() => expect(api.apiGet).toHaveBeenCalledWith(
      `/codal/symbol/${encodeURIComponent("مدیر")}/verified-analysis?limit=20&as_of=2026-12-02`,
    ));
  });

  it("hides ambiguous issuer filings rather than presenting them as verified", async () => {
    const panel = await openPage({ status: "ambiguous_issuer", filings: [filing] });
    await within(panel).findByText(/چند ناشر با این نام پیدا شد/);
    expect(within(panel).queryByText(filing.title)).not.toBeInTheDocument();
  });
});
