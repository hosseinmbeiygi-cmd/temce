import React from "react";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import SmartScreenerPage from "@/app/smart-screener/page";

const api = vi.hoisted(() => ({ apiGet: vi.fn(), apiPost: vi.fn() }));
vi.mock("@/lib/api", () => api);
vi.mock("@/components/FloatingAssistant", () => ({ default: () => null }));
vi.mock("@/components/ErrorBoundary", () => ({ default: ({ children }: { children: React.ReactNode }) => children }));

beforeEach(() => {
  vi.clearAllMocks();
  Object.defineProperty(Element.prototype, "scrollIntoView", { value: vi.fn(), configurable: true });
  api.apiGet.mockResolvedValue({ success: true, data: { items: [], total: 0 } });
});
afterEach(() => cleanup());

async function submit(codal: unknown) {
  api.apiPost.mockResolvedValue({
    success: true,
    data: { text: "گزارش نماد", data: { symbol: "مدیر", ins_code: "65576885779918210", codal } },
  });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><SmartScreenerPage /></QueryClientProvider>);
  const input = screen.getByPlaceholderText("سوال خود را بپرسید...");
  fireEvent.change(input, { target: { value: "مدیر را تحلیل کن" } });
  fireEvent.keyDown(input, { key: "Enter" });
  return screen.findByRole("region", { name: "اطلاعیه‌های کدال" });
}

describe("verified Codal filings in symbol chat reports", () => {
  it("uses the assistant response and preserves verified source links", async () => {
    const section = await submit({ status: "ok", filings: [{
      tracing_no: 123450, published_on: "1405/09/15", title: "صورت‌های مالی میان‌دوره‌ای",
      category: "financial_statements", report_url: "/Reports/Decision.aspx?LetterSerial=AA%3D%3D",
    }] });
    const official = within(section).getByRole("link", { name: "صورت‌های مالی میان‌دوره‌ای" });
    expect(official).toHaveAttribute("href", "https://codal.ir/Reports/Decision.aspx?LetterSerial=AA%3D%3D");
    expect(official).toHaveAttribute("rel", "noopener noreferrer");
    expect(section).toHaveTextContent("1405/09/15");
    expect(section).toHaveTextContent("صورت‌های مالی");
    expect(section).toHaveTextContent("123450");
    expect(screen.getByRole("link", { name: "تابلوی رسمی" }).getAttribute("href")).toContain("65576885779918210");
    expect(screen.getByRole("link", { name: "جست‌وجوی اطلاعیه‌های کدال" })).toBeVisible();
  });

  it("shows a title but never links to an off-domain or script URL", async () => {
    const section = await submit({ status: "ok", filings: [
      { title: "عنوان اول", report_url: "https://codal.ir.evil.example/Reports/a" },
      { title: "عنوان دوم", report_url: "javascript:alert(1)" },
      { title: "عنوان سوم", report_url: "//evil.example/Reports/Decision.aspx" },
      { title: "عنوان چهارم", report_url: "https://www.codal.ir@evil.example/Reports/a" },
    ] });
    expect(section).toHaveTextContent("عنوان اول");
    expect(section).toHaveTextContent("عنوان چهارم");
    expect(within(section).queryByRole("link")).not.toBeInTheDocument();
  });

  it("distinguishes unavailable data from an empty successful result", async () => {
    const section = await submit({ status: "unavailable", filings: [] });
    expect(section).toHaveTextContent("اطلاعیه‌های کدال فعلاً قابل دریافت نیستند.");
    expect(section).not.toHaveTextContent("اطلاعیه‌ای پیدا نشد");
  });

  it("identifies a checked range with no results", async () => {
    const section = await submit({ status: "empty", filings: [] });
    expect(section).toHaveTextContent("در بازهٔ بررسی‌شده اطلاعیه‌ای پیدا نشد.");
  });
});
