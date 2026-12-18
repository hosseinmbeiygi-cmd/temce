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

let client: QueryClient | undefined;
beforeEach(() => vi.resetAllMocks());
afterEach(() => { cleanup(); client?.clear(); });

const ordinaryEmpty = { success: true, data: { items: [], total: 0, page: 1, page_size: 50 } };
const report = {
  id: "00012345678901234567890",
  l18: "فولاد",
  l30: "Exact issuer",
  title: "Exact filing first page",
  code: "monthly_activity",
  audit_status: "audited",
  date_publish: "1405-09-15",
  gregorian_date: "2026-12-06",
  link_pdf: "https://codal.ir.bad.example/Reports/Decision.aspx?LetterSerial=FAKE",
  link_attachment: "/Reports/Decision.aspx?LetterSerial=AA%3D",
};

function open(resolver: (url: URL) => unknown) {
  api.apiGet.mockImplementation(async (url: string) => {
    const path = new URL(url, "https://fixture.invalid");
    if (path.pathname === "/codal") return ordinaryEmpty;
    expect(path.pathname).toBe("/codal/brsapi-search");
    return resolver(path);
  });
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><CodalPage /></QueryClientProvider>);
}

const turnAuditOn = () => fireEvent.click(screen.getByRole("button", { name: "✓ حسابرسی شده" }));
const emptyMessage = "هیچ اطلاعیه‌ای یافت نشد";
const latestSearch = () => {
  const matching = (api.apiGet.mock.calls as string[][]).filter(([url]) => url.startsWith("/codal/brsapi-search?"));
  return new URL(matching.at(-1)?.[0] ?? "/", "https://fixture.invalid");
};

describe("local advanced Codal list", () => {
  it("renders the singular archive response, exact identity, safe links and the next filtered page", async () => {
    const view = open(url => {
      const page = url.searchParams.get("page");
      return {
        success: true,
        data: {
          count_announcement: 21,
          count_page: 2,
          announcement: [page === "2" ? { ...report, id: "0002", title: "Exact filing second page" } : report],
        },
      };
    });
    fireEvent.change(screen.getByPlaceholderText("مثال: فولاد"), { target: { value: " فولاد " } });
    turnAuditOn();
    expect(await screen.findByText(report.title)).toBeInTheDocument();
    const scope = screen.getByText(/فقط اطلاعیه‌های موجود در پایگاه دادهٔ برنامه/);
    expect(scope).toBeVisible();
    expect(scope).toHaveTextContent("این فهرست کامل بودن پوشش کدال رسمی یا اطلاعیه‌های ذخیره‌شده روی دستگاه را نشان نمی‌دهد.");
    const firstCard = view.container.querySelector(`[data-filing-id="${report.id}"]`);
    expect(firstCard).toHaveTextContent(report.l30);
    expect(firstCard).toHaveTextContent("1405/09/15");
    expect(firstCard?.querySelector('a[href="https://codal.ir/Reports/Decision.aspx?LetterSerial=AA%3D"]')).not.toBeNull();
    expect(firstCard?.querySelector('a[href*="bad.example"]')).toBeNull();
    expect(firstCard?.querySelector(`a[href="/codal/${report.id}?source=local"]`)).not.toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "2" }));
    expect(await screen.findByText("Exact filing second page")).toBeInTheDocument();
    expect(screen.queryByText(report.title)).not.toBeInTheDocument();
    expect(latestSearch().searchParams.get("symbol")).toBe("فولاد");
    expect(latestSearch().searchParams.get("audited")).toBe("true");
    expect(latestSearch().searchParams.get("page")).toBe("2");
  });

  it("keeps the old plural alias only when the row has an exact ID", async () => {
    open(() => ({ success: true, data: { count_announcement: 1, count_page: 1, announcements: [report] } }));
    turnAuditOn();
    expect(await screen.findByText(report.title)).toBeInTheDocument();
    expect(screen.getByText(report.l30)).toBeInTheDocument();
  });

  it.each([
    { success: false, data: { count_announcement: 0, count_page: 0, announcement: [] } },
    { success: true, data: { count_announcement: 1, count_page: 1, announcement: [{ ...report, id: "0" }] } },
    { success: true, data: { count_announcement: 1, count_page: 1, announcement: [{ ...report, id: "" }] } },
  ])("does not present failed or unidentifiable responses as empty or fetched (%o)", async payload => {
    open(() => payload);
    await screen.findByText(emptyMessage);
    turnAuditOn();
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.queryByText(emptyMessage)).not.toBeInTheDocument();
    expect(screen.queryByText(report.title)).not.toBeInTheDocument();
  });

  it("submits complete date filters from page one and does not offer an unsupported category", async () => {
    open(() => ({ success: true, data: { count_announcement: 1, count_page: 1, announcement: [report] } }));
    expect(screen.getByRole("combobox")).toBeDisabled();
    fireEvent.change(screen.getByLabelText("از تاریخ"), { target: { value: " ۱۴۰۵-۰۹-۱۵ " } });
    fireEvent.change(screen.getByLabelText("تا تاریخ"), { target: { value: " 2026-12-07 " } });
    expect(latestSearch().pathname).toBe("/");
    fireEvent.click(screen.getByRole("button", { name: /جستجو/ }));
    await waitFor(() => expect(latestSearch().searchParams.get("date_start")).toBe("۱۴۰۵-۰۹-۱۵"));
    expect(latestSearch().searchParams.get("date_end")).toBe("2026-12-07");
    expect(latestSearch().searchParams.get("page")).toBe("1");
    expect(latestSearch().searchParams.has("category")).toBe(false);
  });
});

