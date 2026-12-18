import { Suspense } from "react";
import type { ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import CodalDetailPage from "@/app/codal/[id]/page";

const api = vi.hoisted(() => ({ apiGet: vi.fn() }));
vi.mock("@/lib/api", () => api);
vi.mock("@/components/layout/AppLayout", () => ({
  default: ({ children }: { children: ReactNode }) => <>{children}</>,
}));
vi.mock("next/navigation", () => ({ notFound: () => { throw new Error("fixture not found"); } }));
vi.mock("next/link", () => ({
  default: ({ children, href }: { children: ReactNode; href: string }) => <a href={href}>{children}</a>,
}));

let client: QueryClient | undefined;
beforeEach(() => vi.resetAllMocks());
afterEach(() => { cleanup(); client?.clear(); });

const requested = {
  id: "00042", source: "local", symbol: "AAA", company_name: "Exact local issuer", title: "Exact requested filing",
  date_publish: "2026-12-06", audit_status: "audited", time_publish: "", code: "", summary: "",
  link_attachment: "/Reports/Decision.aspx?LetterSerial=LOCAL%3D",
  link_pdf: "https://codal.ir.bad.example/Reports/Decision.aspx?LetterSerial=FAKE",
};
const unrelated = { ...requested, id: "unrelated", title: "Unrelated newest filing", code: "00042" };

async function open(id: string, source?: string, response: (url: URL) => unknown = () => ({ success: true, data: { ...requested, id } })) {
  api.apiGet.mockImplementation(async (raw: string) => {
    const url = new URL(raw, "https://fixture.invalid");
    if (url.pathname === "/codal/filings/detail") return response(url);
    if (url.pathname.endsWith("/attachments")) {
      return { success: true, data: [
        { id: 1, announcement_id: 42, attachment_type: "pdf", status: "done", storage_path: "scoped-parent.pdf" },
        { id: 2, announcement_id: 43, attachment_type: "pdf", status: "done", storage_path: "wrong-parent.pdf" },
      ] };
    }
    // Deliberate fixture for the former paginated/symbol fallback; must not be used.
    const decoy = { ...unrelated, code: id };
    return { success: true, data: { items: [decoy], announcement: [decoy] } };
  });
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const params = Promise.resolve({ id });
  const searchParams = Promise.resolve({ source });
  const tree = (
    <QueryClientProvider client={client}>
      <Suspense fallback={<span>Loading fixture</span>}>
        <CodalDetailPage params={params} searchParams={searchParams} />
      </Suspense>
    </QueryClientProvider>
  );
  let view!: ReturnType<typeof render>;
  await act(async () => {
    view = render(tree);
    await Promise.all([params, searchParams]);
  });
  return view;
}

describe("Codal exact detail", () => {
  it.each(["00042", "0273e87a-cdb5-42be-91e0-e1d45a9db134", "filing? &%آ"])(
    "routes ID %s without rounding, fallback or requesting a numeric attachment",
    async id => {
      const view = await open(id, "local");
      expect(await screen.findByRole("heading", { name: requested.title })).toBeInTheDocument();
      expect(screen.queryByText(unrelated.title)).not.toBeInTheDocument();
      expect(api.apiGet.mock.calls).toEqual([[`/codal/filings/detail?${new URLSearchParams({ id, source: "local" })}`]]);
      expect(view.container.querySelector('a[href="https://codal.ir/Reports/Decision.aspx?LetterSerial=LOCAL%3D"]')).not.toBeNull();
      expect(view.container.querySelector('a[href*="bad.example"]')).toBeNull();
      expect(view.container.querySelector('a[href*="brsapi.ir"]')).toBeNull();
    },
  );

  it("preserves a bare real legacy ID and renders only attachments from that returned parent", async () => {
    await open("42", undefined, () => ({ success: true, data: { ...requested, id: "42", source: "legacy" } }));
    expect(await screen.findByRole("heading", { name: requested.title })).toBeInTheDocument();
    expect(await screen.findByText("scoped-parent.pdf")).toBeInTheDocument();
    expect(screen.queryByText("wrong-parent.pdf")).not.toBeInTheDocument();
    expect(api.apiGet.mock.calls).toEqual([
      ["/codal/filings/detail?id=42&source=auto"], ["/codal/announcements/42/attachments"],
    ]);
  });

  it("offers an explicit symbol-analysis link after 404 without retrieving any symbol's filing", async () => {
    const ticker = "فولاد";
    await open(ticker, undefined, () => { throw Object.assign(new Error("fixture exact ID missing"), { status: 404 }); });
    expect(await screen.findByText("اطلاعیه‌ای با این شناسه پیدا نشد.")).toBeInTheDocument();
    expect(screen.queryByText(unrelated.title)).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: /تحلیل نماد/ })).toHaveAttribute("href", `/codal/analysis/${encodeURIComponent(ticker)}`);
    expect(api.apiGet.mock.calls).toEqual([[`/codal/filings/detail?${new URLSearchParams({ id: ticker, source: "auto" })}`]]);
  });

  it("does not accept a mismatched ID or fetch any attachments", async () => {
    await open("00042", "local", () => ({ success: true, data: unrelated }));
    await screen.findByRole("alert");
    expect(screen.queryByText(unrelated.title)).not.toBeInTheDocument();
    await waitFor(() => expect(api.apiGet).toHaveBeenCalledTimes(1));
  });
});

